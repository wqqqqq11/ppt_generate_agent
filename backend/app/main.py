import hashlib
import logging
from pathlib import Path

from fastapi import Depends, FastAPI, File, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.core.errors import AppError
from app.core.logging import configure_logging
from app.core.settings import Settings, get_settings
from app.core.storage import LocalStorage
from app.core.time import now
from app.generation_api import generation_router
from app.repositories.database import make_engine, make_sessions
from app.repositories.models import (
    Asset,
    Deck,
    ExportJob,
    Outbox,
    Revision,
    Workspace,
)
from app.schemas.document import (
    CommandRequest,
    CreateDeck,
    DeckSummary,
    Doc,
    ExportRequest,
    ExportView,
    HistoryEntry,
    ImageAssetView,
)
from app.schemas.template import TemplateCatalog
from app.services.asset_library import reference_asset, upload_image
from app.services.definitions import get_catalog, template_asset
from app.services.documents import (
    commit_command,
    create_sample,
    fingerprint,
    lock_workspace,
    new_id,
    read_document,
)
from app.services.documents import (
    get_deck as require_deck,
)

logger = logging.getLogger("ppt_agent")


def create_app(settings: Settings | None = None) -> FastAPI:
    configure_logging()
    settings = settings or get_settings()
    engine = make_engine(settings)
    sessions = make_sessions(engine)
    storage = LocalStorage(settings.data_root)
    app = FastAPI(
        title="Teaching Courseware API",
        version="0.1.0",
        docs_url="/api/docs" if settings.app_profile != "production" else None,
        redoc_url=None,
    )
    app.state.settings, app.state.engine, app.state.sessions = settings, engine, sessions
    logger.info("service_logging_ready service=api level=INFO")
    app.include_router(generation_router(settings, sessions))
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        request_id = new_id()
        request.state.request_id = request_id
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            if origin and origin not in settings.allowed_origins:
                return JSONResponse(
                    {
                        "code": "origin_forbidden",
                        "message": "请求来源未获授权",
                        "requestId": request_id,
                    },
                    status_code=403,
                )
            if request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse(
                    {
                        "code": "origin_forbidden",
                        "message": "禁止跨站修改请求",
                        "requestId": request_id,
                    },
                    status_code=403,
                )
            # Read the stream under a hard bound; Content-Length alone is not trusted.
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                limit = (
                    settings.material_max_bytes + 65536
                    if request.url.path in {"/api/materials", "/api/images"}
                    else 1_000_000
                )
                if len(body) > limit:
                    return JSONResponse(
                        {"code": "request_too_large", "message": "请求内容超过大小上限"},
                        status_code=413,
                    )
            request._body = bytes(body)
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
        )
        if request.url.path.startswith("/api"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(AppError)
    async def application_error(request, error):
        return JSONResponse(
            {
                "code": error.code,
                "message": error.message,
                "details": error.details,
                "requestId": getattr(request.state, "request_id", ""),
            },
            status_code=error.status,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        issues = [
            {"path": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in error.errors()
        ]
        return JSONResponse(
            {
                "code": "validation_error",
                "message": "输入格式不正确",
                "details": {"issues": issues},
            },
            status_code=422,
        )

    @app.exception_handler(IntegrityError)
    async def integrity_error(request, error):
        return JSONResponse(
            {"code": "concurrent_conflict", "message": "请求发生并发冲突，请使用相同请求标识重试"},
            status_code=409,
        )

    @app.exception_handler(Exception)
    async def unexpected_error(request, error):
        # Never log SQL params, payloads, passwords, URLs with credentials, or full prompts.
        logger.error(
            "request_failed request_id=%s error_type=%s",
            getattr(request.state, "request_id", ""),
            type(error).__name__,
        )
        return JSONResponse(
            {
                "code": "internal_error",
                "message": "服务暂时不可用，请稍后重试",
                "requestId": getattr(request.state, "request_id", ""),
            },
            status_code=500,
        )

    def db_session():
        with sessions() as db:
            yield db

    @app.get("/api/health/live")
    def live():
        return {"status": "ok", "version": "0.1.0"}

    @app.get("/api/health/ready")
    def ready(db=Depends(db_session)):
        try:
            if db.get(Workspace, 1) is None:
                raise AppError(503, "workspace_unavailable", "工作空间数据库尚未就绪")
            if not (settings.frontend_dist / "render.html").is_file():
                raise AppError(503, "frontend_not_built", "请先构建前端")
            get_catalog()
        except AppError:
            raise
        except Exception:
            raise AppError(503, "database_unavailable", "数据库或迁移尚未就绪") from None
        return {"status": "ready"}

    @app.get("/api/definitions", response_model=TemplateCatalog, response_model_exclude_none=True)
    def definitions(templateId: str | None = None):
        return get_catalog(templateId)

    @app.get("/api/template-assets/{template_id}/{asset_id}")
    def get_template_asset(template_id: str, asset_id: str):
        payload, media_type = template_asset(template_id, asset_id)
        return Response(payload, media_type=media_type, headers={"Cache-Control": "no-cache"})

    @app.get("/api/decks", response_model=list[DeckSummary])
    def list_decks(db=Depends(db_session)):
        decks = db.scalars(select(Deck).order_by(Deck.updated_at.desc())).all()
        result = []
        for deck in decks:
            saved = db.get(Revision, (deck.id, deck.revision))
            if saved is not None and saved.document.get("schemaVersion") != "0.4.0":
                continue
            doc = read_document(db, deck.id)
            result.append(
                DeckSummary(
                    id=deck.id,
                    title=deck.title,
                    revision=deck.revision,
                    subject=doc.spec.subject,
                    grade=doc.spec.grade,
                    pageCount=len(doc.pages),
                    updatedAt=deck.updated_at.isoformat() + "Z",
                )
            )
        return result

    @app.post("/api/decks", response_model=Doc, status_code=201)
    def new_deck(payload: CreateDeck, db=Depends(db_session)):
        return create_sample(db, payload.idempotencyKey, storage, settings)

    @app.get("/api/decks/{deck_id}", response_model=Doc)
    def get_deck(
        deck_id: str,
        revision: int | None = None,
        db=Depends(db_session),
    ):
        return read_document(db, deck_id, revision)

    @app.post("/api/decks/{deck_id}/commands", response_model=Doc)
    def change_deck(deck_id: str, payload: CommandRequest, db=Depends(db_session)):
        return commit_command(db, deck_id, payload, settings)

    @app.get("/api/decks/{deck_id}/history", response_model=list[HistoryEntry])
    def history(deck_id: str, db=Depends(db_session)):
        require_deck(db, deck_id)
        revisions = db.scalars(
            select(Revision)
            .where(Revision.deck_id == deck_id)
            .order_by(Revision.revision.desc())
            .limit(100)
        )
        return [
            HistoryEntry(
                revision=r.revision, reason=r.reason, createdAt=r.created_at.isoformat() + "Z"
            )
            for r in revisions
        ]

    @app.get("/api/assets/{asset_id}")
    def get_asset(asset_id: str, db=Depends(db_session)):
        asset = db.get(Asset, asset_id)
        if not asset:
            raise AppError(404, "not_found", "素材不存在")
        path = storage.path(asset.storage_key)
        if not path.is_file():
            raise AppError(409, "asset_missing", "素材文件缺失，请联系管理员恢复")
        return FileResponse(
            path,
            media_type=asset.media_type,
            headers={"Content-Security-Policy": "default-src 'none'; sandbox"},
        )

    @app.get("/api/asset-library", response_model=list[ImageAssetView])
    def asset_library(db=Depends(db_session)):
        items = []
        for asset in db.scalars(
            select(Asset)
            .where(Asset.media_type.in_(["image/png", "image/jpeg", "image/webp"]))
            .where(~Asset.storage_key.startswith("data/assets/textbooks/"))
            .limit(100)
        ):
            items.append(
                ImageAssetView(
                    asset=reference_asset(db, asset.id),
                    label="上传图片 " + asset.id[-6:],
                )
            )
        return items

    @app.post("/api/images", response_model=ImageAssetView, status_code=201)
    def image_upload(file: UploadFile = File(...), db=Depends(db_session)):
        return ImageAssetView(
            asset=upload_image(file.file.read(settings.material_max_bytes + 1), db, settings),
            label="上传图片",
        )

    @app.post("/api/decks/{deck_id}/exports", response_model=ExportView, status_code=202)
    def request_export(deck_id: str, payload: ExportRequest, db=Depends(db_session)):
        lock_workspace(db)
        require_deck(db, deck_id)
        digest = fingerprint({"deckId": deck_id, **payload.model_dump()})
        existing = db.scalar(
            select(ExportJob).where(
                ExportJob.deck_id == deck_id, ExportJob.idempotency_key == payload.idempotencyKey
            )
        )
        if existing:
            if existing.payload_hash != digest:
                raise AppError(409, "idempotency_conflict", "同一个请求标识不能用于不同导出")
            return export_view(existing)
        doc = read_document(db, deck_id, payload.revision)
        if (
            any(e.type == "formula" for p in doc.pages for e in p.elements)
            and not payload.acceptLossy
        ):
            raise AppError(
                422, "lossy_confirmation_required", "当前公式按图片导出，请先确认编辑能力变化"
            )
        active = (
            db.scalar(
                select(func.count())
                .select_from(ExportJob)
                .where(ExportJob.status.in_(["queued", "running"]))
            )
            or 0
        )
        if active >= settings.max_active_exports:
            raise AppError(429, "export_quota", "已有导出任务等待处理，请完成或取消后再试")
        job = ExportJob(
            id=new_id(),
            deck_id=deck_id,
            revision=payload.revision,
            idempotency_key=payload.idempotencyKey,
            payload_hash=digest,
            status="queued",
            attempt=0,
        )
        db.add(job)
        db.flush()
        db.add(Outbox(id=new_id(), export_id=job.id))
        db.commit()
        logger.info(
            "export_queued deck_id=%s revision=%s", deck_id, job.revision, extra={"job_id": job.id}
        )
        return export_view(job)

    def require_export(db, export_id):
        job = db.get(ExportJob, export_id)
        if not job:
            raise AppError(404, "not_found", "导出任务不存在")
        return job

    def export_view(job):
        return ExportView(
            id=job.id,
            deckId=job.deck_id,
            revision=job.revision,
            status=job.status,
            attempt=job.attempt,
            report=job.report,
            errorCode=job.error_code,
        )

    @app.get("/api/decks/{deck_id}/exports", response_model=list[ExportView])
    def list_exports(deck_id: str, db=Depends(db_session)):
        require_deck(db, deck_id)
        jobs = db.scalars(
            select(ExportJob)
            .where(ExportJob.deck_id == deck_id)
            .order_by(ExportJob.created_at.desc())
            .limit(20)
        )
        return [export_view(job) for job in jobs]

    @app.get("/api/exports/{export_id}", response_model=ExportView)
    def get_export(export_id: str, db=Depends(db_session)):
        return export_view(require_export(db, export_id))

    @app.post("/api/exports/{export_id}/cancel", response_model=ExportView)
    def cancel_export(export_id: str, db=Depends(db_session)):
        job = require_export(db, export_id)
        db.execute(
            update(ExportJob)
            .where(ExportJob.id == job.id, ExportJob.status.in_(["queued", "running"]))
            .values(status="cancelled", updated_at=now())
        )
        db.commit()
        db.refresh(job)
        return export_view(job)

    @app.get("/api/exports/{export_id}/download")
    def download(export_id: str, db=Depends(db_session)):
        job = require_export(db, export_id)
        if job.status != "succeeded" or not job.storage_key:
            raise AppError(409, "artifact_not_ready", "文件尚未准备完成")
        path = storage.path(job.storage_key)
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != job.sha256:
            raise AppError(409, "artifact_missing", "导出文件缺失或损坏，请重新导出")
        return FileResponse(
            path,
            media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            filename=f"课件-修订{job.revision}.pptx",
        )

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str):
        if path.startswith("api/"):
            raise AppError(404, "not_found", "接口不存在")
        candidate = (settings.frontend_dist / path).resolve()
        if not candidate.is_relative_to(settings.frontend_dist):
            raise AppError(404, "not_found", "页面不存在")
        if candidate.is_file():
            return FileResponse(candidate)
        if Path(path).suffix:
            raise AppError(404, "not_found", "资源不存在")
        index = settings.frontend_dist / "index.html"
        if not index.is_file():
            raise AppError(503, "frontend_not_built", "请先构建前端或使用开发服务器")
        return FileResponse(index)

    return app


app = create_app()
