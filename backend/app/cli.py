import argparse
import json
import logging
import sys
import time

from app.core.logging import configure_logging
from app.core.settings import APP_ROOT, get_settings
from app.repositories.database import make_engine, make_sessions
from app.repositories.models import Workspace


def main():
    configure_logging()
    parser = argparse.ArgumentParser(description="课件服务管理入口")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("contracts")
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
    args = parser.parse_args()
    logging.getLogger("ppt_agent.cli").info(
        "service_logging_ready service=%s level=INFO", args.command
    )
    settings = get_settings()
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
