"""Manage uploaded template records, immutable sources and import lifecycle commands."""

import logging

from app.core.errors import AppError
from app.core.identifiers import digest
from app.core.storage import LocalStorage
from app.core.time import now
from app.repositories.models import NativeTemplate
from app.schemas.native_template import NativeTemplateSummary
from app.services.workspace import lock_workspace

logger = logging.getLogger("ppt_agent.native_templates")


def require_template(db, template_id):
    row = db.get(NativeTemplate, template_id)
    if row is None or row.status == "deleted":
        raise AppError(404, "template_missing", "模板不存在")
    return row


def template_view(row):
    report = row.report or {}
    preview = report.get("preview") or {}
    active = [page for page in (row.bindings or {}).get("prototypes", []) if page.get("enabled")]
    has_dynamic_media = any(slot.get("kind") in {"audio", "video"} for page in active for slot in page.get("slots", []))
    cover = next((page for page in active if page.get("activities") == ["cover"]), None)
    excluded = sorted({page["pageNumber"] for page in report.get("excludedPages", [])})
    description = f"已识别 {len(active)} 种可复用页面，可生成课件。"
    if has_dynamic_media:
        description = f"已识别 {len(active)} 种可复用页面，可按实际区域规划图、音、视频，确认大纲后自动生成素材并嵌入课件。"
    if excluded:
        description += "未纳入生成的原页：" + "、".join(f"第 {number} 页" for number in excluded) + "。"
    error = report.get("error") or {}
    details = error.get("details") or {}
    location = (f"第 {details['pageNumber']} 页" if details.get("pageNumber") else "") + (f"「{details['objectName']}」" if details.get("objectName") else "")
    error_message = f"{location}：{error['message']}" if location and error.get("message") else error.get("message")
    return NativeTemplateSummary(id=row.id, name=row.name, description=description if row.status == "enabled" else "正在自动处理上传的 PPTX", status=row.status, stage="complete" if row.status == "enabled" else row.status if row.status in {"failed", "cancelled"} else report.get("stage", "queued"), pageCount=len(row.scan.get("slides", [])), usablePageCount=len(active) if row.status == "enabled" else 0, generationReady=row.status == "enabled", completedPages=report.get("completedPages", 0), previewReady=preview.get("status") == "ready", previewPage=cover["pageNumber"] if cover else active[0]["pageNumber"] if active else 1, error=error_message)


def read_source(row, settings):
    path = LocalStorage(settings.data_root).path(row.source_key)
    if not path.is_file():
        raise AppError(409, "template_source_missing", "上传的 PPTX 文件缺失，请重新上传")
    payload = path.read_bytes()
    if digest(payload) != row.source_sha256:
        raise AppError(409, "template_source_changed", "上传的 PPTX 指纹不一致，自动处理已停止")
    return payload


def import_template(db, settings, filename, payload, upload_key):
    if not filename.lower().endswith(".pptx"):
        raise AppError(422, "pptx_extension", "请选择 .pptx 文件")
    if not payload:
        raise AppError(422, "pptx_empty", "上传的 PPTX 文件为空", receivedBytes=0)
    sha = digest(payload)
    storage = LocalStorage(settings.data_root)
    key = f"data/native-templates/{upload_key}/source/{sha}/template.pptx"
    lock_workspace(db)
    existing = db.get(NativeTemplate, upload_key)
    if existing:
        if existing.status == "deleted":
            raise AppError(409, "template_deleted", "这次上传对应的模板已删除，请重新选择文件上传")
        if existing.source_sha256 != sha:
            raise AppError(409, "idempotency_conflict", "同一次上传不能用于不同文件")
        db.commit()
        return existing
    storage.publish(key, payload)
    row = NativeTemplate(id=upload_key, name=filename[:-5].strip()[:160] or "未命名模板", status="queued", etag=sha, source_key=key, source_sha256=sha, scan={}, bindings=None, active_input=None, report={"stage": "scanning", "completedPages": 0, "phaseAttempts": {}}, import_attempt=0)
    db.add(row)
    db.commit()
    logger.info("template_import_queued template_id=%s", row.id)
    return row


def retry_template(db, template_id):
    lock_workspace(db)
    row = require_template(db, template_id)
    if row.status in {"queued", "processing", "enabled"}:
        db.commit()
        return row
    if row.status not in {"failed", "cancelled"}:
        raise AppError(409, "template_state", "当前模板无法重试，请重新上传")
    report = dict(row.report)
    report.pop("error", None)
    report["phaseAttempts"] = {}
    if report.get("resumeStage") == "binding" and report.get("completedPages", 0) >= len(row.scan.get("slides", [])):
        report.update(recognitions=[], completedPages=0)
        report.pop("pendingRepair", None)
        report.pop("excludedPages", None)
    report["stage"] = report.get("resumeStage", "scanning")
    row.report, row.status, row.dispatched_at, row.lease_until = report, "queued", None, None
    row.updated_at = now()
    db.commit()
    return row


def cancel_template(db, template_id):
    lock_workspace(db)
    row = require_template(db, template_id)
    if row.status in {"queued", "processing"}:
        row.report = {**row.report, "resumeStage": row.report.get("stage", "scanning")}
        row.status, row.lease_until, row.updated_at = "cancelled", None, now()
    db.commit()
    return row


def delete_template(db, template_id):
    """Remove catalog availability without breaking pinned generation inputs."""
    lock_workspace(db)
    row = db.get(NativeTemplate, template_id)
    if row is None:
        raise AppError(404, "template_missing", "模板不存在")
    if row.status == "deleted":
        db.commit()
        return
    # import workers commit only while status=processing and attempt matches;
    # invalidating both prevents an in-flight import from resurrecting this row.
    row.report = {**row.report, "deletedAt": now().isoformat(), "previousStatus": row.status}
    row.status = "deleted"
    row.import_attempt += 1
    row.lease_until = None
    row.dispatched_at = None
    row.updated_at = now()
    db.commit()
    logger.info("template_deleted template_id=%s pinned_packages_retained=true", template_id)
