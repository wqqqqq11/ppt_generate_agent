from fastapi import APIRouter, Depends, File, Query, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select

from app.core.errors import AppError
from app.core.storage import LocalStorage
from app.core.time import now
from app.repositories.models import Command, NativeTemplate, Revision
from app.schemas.native_template import NativeDeck, NativeRuntimeConfig, NativeTemplateSummary, RestoreNativeRevision, SUPPORTED_BINDING_VERSIONS
from app.services.courseware.revisions import native_revision, revision_bytes
from app.core.identifiers import fingerprint, new_id
from app.services.workspace import lock_workspace
from app.services.templates.registry import cancel_template, delete_template, import_template, require_template, retry_template, template_view
from app.schemas.native_web import WebPresentation, WebSave
from app.services.courseware.views import public_view, web_view
from app.services.courseware.editing import save_web

PPTX_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def native_router(settings, sessions):
    router = APIRouter(prefix="/api")
    storage = LocalStorage(settings.data_root)

    def session():
        with sessions() as db:
            yield db

    @router.get("/native/config", response_model=NativeRuntimeConfig)
    def config():
        return NativeRuntimeConfig(maxUploadBytes=None)

    @router.get("/templates", response_model=list[NativeTemplateSummary])
    def templates(enabled: bool = False, db=Depends(session)):
        query = select(NativeTemplate).where(NativeTemplate.status != "deleted").order_by(NativeTemplate.created_at.desc(), NativeTemplate.id)
        if enabled:
            query = query.where(NativeTemplate.status == "enabled", NativeTemplate.bindings["schemaVersion"].as_string().in_(SUPPORTED_BINDING_VERSIONS))
        return [template_view(row) for row in db.scalars(query)]

    @router.post("/templates", response_model=NativeTemplateSummary, status_code=202)
    def upload(idempotencyKey: str = Query(pattern=r"^[a-zA-Z0-9_-]{1,80}$"), file: UploadFile = File(...), db=Depends(session)):
        return template_view(import_template(db, settings, file.filename or "", file.file.read(), idempotencyKey))

    @router.get("/templates/{template_id}", response_model=NativeTemplateSummary)
    def template(template_id: str, db=Depends(session)):
        return template_view(require_template(db, template_id))

    @router.delete("/templates/{template_id}", status_code=204, response_class=Response)
    def remove_template(template_id: str, db=Depends(session)):
        delete_template(db, template_id)
        return Response(status_code=204)

    @router.post("/templates/{template_id}/retry", response_model=NativeTemplateSummary)
    def retry_import(template_id: str, db=Depends(session)):
        return template_view(retry_template(db, template_id))

    @router.post("/templates/{template_id}/cancel", response_model=NativeTemplateSummary)
    def cancel_import(template_id: str, db=Depends(session)):
        return template_view(cancel_template(db, template_id))

    @router.get("/templates/{template_id}/preview/{page_number}")
    def preview_page(template_id: str, page_number: int, db=Depends(session)):
        row = require_template(db, template_id)
        preview = row.report.get("preview") or {}
        keys = preview.get("pageKeys", [])
        if row.status != "enabled" or preview.get("sourceSha256") != row.source_sha256 or page_number < 1 or page_number > len(keys):
            raise AppError(404, "preview_missing", "模板尚未处理完成")
        path = storage.path(keys[page_number - 1])
        if not path.is_file():
            raise AppError(409, "preview_missing", "模板预览文件缺失")
        return FileResponse(path, media_type="image/png")

    @router.get("/native/decks/{deck_id}/revisions/{revision}/file")
    def native_download(deck_id: str, revision: int, db=Depends(session)):
        _, row, doc = native_revision(db, deck_id, revision)
        revision_bytes(row, settings)
        return FileResponse(storage.path(row.pptx_key), media_type=PPTX_TYPE, filename=f"{doc.title}-修订{revision}.pptx")

    @router.get("/native/decks/{deck_id}/revisions/{revision}/preview/{page_number}")
    def deck_preview(deck_id: str, revision: int, page_number: int, db=Depends(session)):
        _, row, doc = native_revision(db, deck_id, revision)
        revision_bytes(row, settings)
        keys = doc.render.get("pageKeys", [])
        if doc.render.get("sourceSha256") != row.pptx_sha256 or page_number < 1 or page_number > len(keys):
            raise AppError(404, "preview_missing", "该修订的原生预览尚未就绪")
        return FileResponse(storage.path(keys[page_number - 1]), media_type="image/png")

    @router.get("/native/decks/{deck_id}/web", response_model=WebPresentation)
    def browser_view(deck_id: str, revision: int | None = None, db=Depends(session)):
        _, row, document = native_revision(db, deck_id, revision)
        return public_view(row, document, settings)

    @router.post("/native/decks/{deck_id}/web", response_model=NativeDeck)
    def browser_save(deck_id: str, payload: WebSave, db=Depends(session)):
        return save_web(db, settings, deck_id, payload)

    @router.get("/native/decks/{deck_id}/revisions/{revision}/background/{page_number}")
    def browser_background(deck_id: str, revision: int, page_number: int, db=Depends(session)):
        _, row, _ = native_revision(db, deck_id, revision)
        view = web_view(row, settings)
        if not 1 <= page_number <= len(view["pages"]):
            raise AppError(404, "web_page_missing", "网页画布页面不存在")
        path = storage.path(view["pages"][page_number - 1]["backgroundKey"])
        if not path.is_file():
            raise AppError(409, "web_background_missing", "网页背景缓存缺失，原生 PPTX 修订仍保留，请恢复受管数据")
        return FileResponse(path, media_type="image/png")

    @router.get("/native/decks/{deck_id}/revisions/{revision}/media/{sha256}")
    def browser_media(deck_id: str, revision: int, sha256: str, db=Depends(session)):
        _, row, _ = native_revision(db, deck_id, revision)
        view = web_view(row, settings)
        allowed = {value for page in view["pages"] for obj in page["objects"] for value in (obj.get("mediaSha256"), obj.get("posterSha256")) if value}
        if sha256 not in allowed:
            raise AppError(404, "web_media_missing", "图片不属于此 PPTX 修订")
        path = storage.path(f"data/native-web-media/{sha256}.png")
        if not path.is_file():
            raise AppError(409, "web_media_missing", "网页图片缓存缺失，原生 PPTX 修订仍保留，请恢复受管数据")
        return FileResponse(path, media_type="image/png")

    @router.get("/native/decks/{deck_id}/revisions/{revision}/playable/{sha256}")
    def browser_playable(deck_id: str, revision: int, sha256: str, db=Depends(session)):
        _, row, _ = native_revision(db, deck_id, revision)
        view = web_view(row, settings)
        record = next((obj for page in view["pages"] for obj in page["objects"] if obj.get("mediaFileSha256") == sha256 and obj.get("kind") in {"audio", "video"}), None)
        if record is None:
            raise AppError(404, "web_media_missing", "音视频不属于此 PPTX 修订")
        path = storage.path(record["mediaFileKey"])
        if not path.is_file():
            raise AppError(409, "web_media_missing", "网页媒体缓存缺失，原生 PPTX 修订仍保留")
        # FileResponse serves byte ranges for native browser seeking.
        return FileResponse(path, media_type=record["mediaType"], headers={"Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"})

    @router.post("/native/decks/{deck_id}/restore", response_model=NativeDeck)
    def restore(deck_id: str, payload: RestoreNativeRevision, db=Depends(session)):
        lock_workspace(db)
        deck, _, _ = native_revision(db, deck_id)
        sha = fingerprint(payload.model_dump())
        old = db.scalar(select(Command).where(Command.deck_id == deck_id, Command.idempotency_key == payload.idempotencyKey))
        if old:
            if old.payload_hash != sha:
                raise AppError(409, "idempotency_conflict", "同一恢复请求不能携带不同内容")
            return native_revision(db, deck_id, old.result_revision)[2]
        if deck.revision != payload.baseRevision:
            raise AppError(409, "revision_conflict", "课件已有更新，请刷新后恢复")
        _, source, document = native_revision(db, deck_id, payload.revision)
        revision_bytes(source, settings)
        document.revision = deck.revision + 1
        raw = document.model_dump(mode="json")
        db.add(Revision(deck_id=deck_id, revision=document.revision, document=raw, input_hash=fingerprint(raw), reason=f"恢复原生修订 {payload.revision}", pptx_key=source.pptx_key, pptx_sha256=source.pptx_sha256))
        db.add(Command(id=new_id(), deck_id=deck_id, idempotency_key=payload.idempotencyKey, payload_hash=sha, result_revision=document.revision, payload=payload.model_dump()))
        deck.revision, deck.updated_at = document.revision, now()
        db.commit()
        return document

    return router
