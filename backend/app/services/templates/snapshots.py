"""Pin and verify immutable native PPTX/bindings pairs for generation tasks."""

import json

from pydantic import ValidationError
from sqlalchemy import select

from app.core.errors import AppError
from app.core.identifiers import digest, fingerprint
from app.core.storage import LocalStorage
from app.repositories.models import NativeTemplate
from app.schemas.native_template import NativeBindings, SUPPORTED_BINDING_VERSIONS
from app.services.pptx.scan import scan
from app.services.templates.registry import require_template
from app.services.templates.validation import validate_bindings


def snapshot_template(db, settings, template_id):
    if template_id == "auto":
        candidates = db.scalars(select(NativeTemplate).where(NativeTemplate.status == "enabled", NativeTemplate.bindings["schemaVersion"].as_string().in_(SUPPORTED_BINDING_VERSIONS)).order_by(NativeTemplate.created_at, NativeTemplate.id))
        row = next(iter(candidates), None)
        if row is None:
            raise AppError(422, "template_required", "请先在模板中心上传 PPTX，等待解析和绑定完成")
    else:
        row = require_template(db, template_id)
    if row.status != "enabled" or not row.active_input:
        raise AppError(422, "template_not_enabled", "请选择自动处理已完成的原生模板")
    _, _, scanned = load_snapshot(row.active_input, settings)
    return dict(row.active_input), len(scanned["slides"])


def load_snapshot(snapshot, settings):
    storage = LocalStorage(settings.data_root)
    try:
        source_path = storage.path(snapshot["sourceKey"])
        binding_path = storage.path(snapshot["bindingsKey"])
        if source_path.parent != binding_path.parent or source_path.name != "template.pptx" or binding_path.name != "bindings.json" or snapshot.get("packageFingerprint") != fingerprint({"sourceSha256": snapshot["sourceSha256"], "bindingsSha256": snapshot["bindingsSha256"]}):
            raise AppError(409, "template_pair_invalid", "任务的原生模板包不是同一组已启用输入")
        pptx = source_path.read_bytes()
        binding_bytes = binding_path.read_bytes()
        raw = json.loads(binding_bytes)
        if digest(pptx) != snapshot["sourceSha256"] or digest(binding_bytes) != snapshot["bindingsSha256"] or fingerprint(raw) != snapshot["bindingsSha256"]:
            raise AppError(409, "template_input_changed", "任务固定的模板输入指纹不一致")
        if raw.get("schemaVersion") not in SUPPORTED_BINDING_VERSIONS:
            raise AppError(409, "template_protocol_changed", "模板绑定格式已更新，请重新上传原 PPTX 解析后新建生成任务；原课件和源文件仍保留")
        bindings = NativeBindings.model_validate(raw)
        scanned = scan(pptx, settings)
        if bindings.templateId != snapshot["templateId"]:
            raise AppError(409, "template_identity", "任务模板标识不一致")
        report = validate_bindings(bindings, scanned)
        if not report["valid"]:
            raise AppError(422, "template_invalid", "任务固定模板未通过一致性校验", **report)
        return pptx, bindings, scanned
    except (OSError, KeyError, ValueError, ValidationError) as error:
        raise AppError(409, "template_input_missing", "任务固定模板文件缺失或配置损坏", errorType=type(error).__name__) from error
