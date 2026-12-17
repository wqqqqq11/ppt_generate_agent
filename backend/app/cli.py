import argparse
import json
import logging
import sys
import time
from dataclasses import asdict
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from app.core.logging import configure_logging
from app.core.settings import APP_ROOT, Settings, get_settings
from app.repositories.database import make_engine, make_sessions
from app.repositories.models import Workspace


def _textbook_images(args: argparse.Namespace, settings: Settings) -> dict:
    from app.core.storage import LocalStorage
    from app.services.textbook_embedding import LocalQwenEmbedder
    from app.services.textbook_images import (
        check_images,
        import_images,
        read_manifest,
        search_images,
        selected_images,
    )

    manifest_path = args.manifest.resolve(strict=True)
    manifest = read_manifest(manifest_path)
    rows, skipped = selected_images(manifest, args.unit)
    if args.action == "import" and args.dry_run:
        return {
            "library_id": manifest.version_id,
            "images": len(rows),
            "by_unit": check_images(manifest_path.parent, rows, settings.material_max_bytes),
            "skipped_tables": skipped,
        }

    embedder = LocalQwenEmbedder(args.model_dir, args.device)
    engine = make_engine(settings)
    sessions = make_sessions(engine)
    try:
        if args.action == "import":
            with sessions.begin() as db:
                return asdict(
                    import_images(
                        db,
                        LocalStorage(settings.data_root),
                        manifest_path.parent,
                        manifest,
                        embedder,
                        unit=args.unit,
                        max_bytes=settings.material_max_bytes,
                    )
                )
        with sessions() as db:
            hits = search_images(
                db, manifest.version_id, args.unit, args.query, embedder, args.limit
            )
        return {
            "library_id": manifest.version_id,
            "unit": args.unit,
            "results": [asdict(hit) for hit in hits],
        }
    finally:
        engine.dispose()


def main():
    configure_logging()
    parser = argparse.ArgumentParser(description="课件服务管理入口")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("contracts")
    sub.add_parser("check-templates", help="仅校验模板配置、引用和固定素材，不连接数据库或模型")
    worker = sub.add_parser(
        "export-worker", help="本地串行执行器，复用正式导出服务；生产使用 Celery"
    )
    worker.add_argument("--once", action="store_true")
    generation_worker = sub.add_parser(
        "generation-worker", help="本地课件生成执行器，生产使用 Celery"
    )
    generation_worker.add_argument("--once", action="store_true")
    sub.add_parser("outbox-dispatch")
    sub.add_parser("doctor")
    textbook_worker = sub.add_parser(
        "textbook-worker", help="加载本地向量模型并运行专用教材生成队列"
    )
    textbook_worker.add_argument(
        "--loglevel", default="INFO", choices=("INFO", "WARNING", "ERROR", "DEBUG")
    )
    textbooks = sub.add_parser("textbook-images", help="离线导入教材图片和按单元检索")
    actions = textbooks.add_subparsers(dest="action", required=True)
    importer = actions.add_parser("import", help="读取清单并增量入库")
    importer.add_argument("--unit", help="仅同步指定单元，例如 unit-01")
    importer.add_argument("--dry-run", action="store_true", help="离线核对清单、文件和哈希")
    searcher = actions.add_parser("search", help="在指定教材单元内通过文字搜图")
    searcher.add_argument("--unit", required=True, help="单元编号，例如 unit-01")
    searcher.add_argument("--query", required=True, help="描述需要的图片")
    searcher.add_argument("--limit", type=int, default=5)
    for action in (importer, searcher):
        action.add_argument(
            "--manifest", required=True, type=Path, help="教材素材清单 manifest.json"
        )
        action.add_argument(
            "--model-dir", type=Path, default=APP_ROOT / "models/Qwen3-VL-Embedding-2B"
        )
        action.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    args = parser.parse_args()
    logging.getLogger("ppt_agent.cli").info(
        "service_logging_ready service=%s level=INFO", args.command
    )
    settings = get_settings()
    if args.command == "textbook-worker":
        from app.services.textbook_retrieval import warmup_textbook_model
        from app.services.worker_readiness import textbook_worker_readiness
        from app.worker import celery_app

        with textbook_worker_readiness(settings):
            try:
                warmup_textbook_model(settings)
            except (ValueError, RuntimeError, ImportError, OSError) as error:
                logging.getLogger("ppt_agent.cli").exception("textbook_worker_start_failed")
                parser.exit(
                    1, f"教材生成 Worker 启动失败：{type(error).__name__}，请查看上方日志。\n"
                )
            exit_code = celery_app.worker_main(
                [
                    "worker",
                    "-Q",
                    "textbook",
                    "--pool=solo",
                    "--concurrency=1",
                    f"--loglevel={args.loglevel}",
                    "--hostname=textbook@%h",
                ]
            )
            if exit_code:
                raise SystemExit(exit_code)
        return
    if args.command == "textbook-images":
        try:
            result = _textbook_images(args, settings)
        except (OSError, ValueError, RuntimeError) as error:
            parser.exit(1, f"教材图片处理失败：{error}\n")
        except SQLAlchemyError as error:
            detail = getattr(
                getattr(getattr(error, "orig", None), "diag", None), "message_primary", None
            )
            parser.exit(1, f"教材图片数据库操作失败：{detail or type(error).__name__}\n")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command == "check-templates":
        from app.core.errors import AppError
        from app.services.definitions import get_catalog

        try:
            index = get_catalog()
            checked = []
            for entry in index["templates"]:
                catalog = get_catalog(entry["id"])
                checked.append(
                    {
                        "id": catalog["id"],
                        "name": catalog["name"],
                        "layoutCount": len(catalog["layouts"]),
                        "assetCount": len(catalog["assets"]),
                        "capabilities": catalog["capabilities"],
                        "fingerprint": catalog["fingerprint"],
                    }
                )
        except AppError as error:
            print(
                json.dumps(
                    {"code": error.code, "message": error.message, "details": error.details},
                    ensure_ascii=False,
                ),
                file=sys.stderr,
            )
            raise SystemExit(1) from error
        print(json.dumps({"templates": checked}, ensure_ascii=False, indent=2))
        return
    if args.command == "contracts":
        from app.main import app

        target = APP_ROOT / "contracts" / "generated" / "openapi.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=2) + "\n", "utf-8")
        print("OpenAPI contracts generated")
        return
    engine = make_engine(settings)
    sessions = make_sessions(engine)
    if args.command == "generation-worker":
        if settings.app_profile == "production":
            sys.exit("生产环境使用 Celery Worker 与 outbox-dispatch")
        from sqlalchemy import or_, select

        from app.core.time import now
        from app.repositories.models import GenerationJob
        from app.services.generation import run_generation

        try:
            while True:
                with sessions() as db:
                    ids = db.scalars(
                        select(GenerationJob.id)
                        .where(
                            or_(
                                GenerationJob.status == "queued",
                                (GenerationJob.status == "running")
                                & (GenerationJob.lease_until < now()),
                            )
                        )
                        .order_by(GenerationJob.created_at)
                    ).all()
                for job_id in ids:
                    run_generation(job_id, settings, sessions)
                if args.once:
                    break
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    elif args.command == "export-worker":
        if settings.app_profile == "production":
            sys.exit("生产环境使用 Celery Worker 与 outbox-dispatch")
        from app.services.exports import pending_jobs, run_export

        try:
            while True:
                for job_id in pending_jobs(sessions):
                    run_export(job_id, settings, sessions)
                if args.once:
                    break
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    elif args.command == "outbox-dispatch":
        from app.worker import dispatch_outbox

        try:
            while True:
                dispatch_outbox(settings, sessions)
                time.sleep(2)
        except KeyboardInterrupt:
            pass
    elif args.command == "doctor":
        from app.services.definitions import get_catalog

        with sessions() as db:
            if db.get(Workspace, 1) is None:
                sys.exit("Workspace database is not ready. Run the schema upgrade first.")
        print(
            f"profile={settings.app_profile}; database=ready; definitions={get_catalog()['version']}"
        )
        print(
            f"frontend={'ready' if (settings.frontend_dist / 'render.html').exists() else 'not-built'}"
        )
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chromium")
            print(f"chromium={browser.version}")
            browser.close()


if __name__ == "__main__":
    main()
