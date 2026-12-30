"""Lease-backed scanning, binding and original-source preview publication."""

import json
import logging
from datetime import timedelta
from time import perf_counter

from pydantic import ValidationError
from sqlalchemy import and_, or_, update

from app.core.errors import AppError
from app.core.identifiers import fingerprint
from app.core.storage import LocalStorage
from app.core.time import now
from app.prompts.templates import RECOGNIZER, REPAIR_RECOGNITION
from app.repositories.models import NativeTemplate
from app.schemas.native_template import NativeBindings
from app.schemas.template_recognition import ObjectRecognitionRepair, PageRecognitionChoices
from app.services.model.client import generate_json
from app.services.model.diagnostics import ModelDiagnostics
from app.services.pptx.render import render_native
from app.services.pptx.scan import SCAN_VERSION, scan
from app.services.templates.bindings import bindings_for_prototypes, compile_bindings, compile_page
from app.services.templates.recognition import complete_recognition, recognition_context
from app.services.templates.repairs import apply_repair, repair_context, repair_scope
from app.services.templates.registry import read_source, require_template
from app.services.templates.naming import validate_named_template
from app.services.templates.diagnostics import log_template_failure
from app.services.templates.validation import validate_bindings
from app.services.workspace import lock_workspace

logger = logging.getLogger("ppt_agent.native_templates")


def _checkpoint(sessions, template_id, attempt, **values):
    with sessions() as db:
        lock_workspace(db)
        changed = db.execute(update(NativeTemplate).where(NativeTemplate.id == template_id, NativeTemplate.status == "processing", NativeTemplate.import_attempt == attempt, NativeTemplate.lease_until >= now()).values(**values, lease_until=None, dispatched_at=None, updated_at=now()))
        db.commit()
        return changed.rowcount == 1


def run_template_import(template_id, settings, sessions):
    with sessions() as db:
        lock_workspace(db)
        row = db.get(NativeTemplate, template_id)
        if row is None or row.status not in {"queued", "processing"}:
            return False
        if row.status == "processing" and row.lease_until and row.lease_until > now():
            return False
        attempt = row.import_attempt + 1
        report = dict(row.report)
        stage = report.get("stage", "scanning")
        phase = f"binding-{report.get('completedPages', 0)}" if stage == "binding" else stage
        phase_attempts = dict(report.get("phaseAttempts", {}))
        phase_attempts[phase] = phase_attempts.get(phase, 0) + 1
        report["phaseAttempts"] = phase_attempts
        claimed = db.execute(update(NativeTemplate).where(NativeTemplate.id == template_id, NativeTemplate.import_attempt == row.import_attempt, or_(NativeTemplate.status == "queued", and_(NativeTemplate.status == "processing", NativeTemplate.lease_until < now()))).values(status="processing", import_attempt=attempt, lease_until=now() + timedelta(seconds=settings.generation_lease_seconds), report=report, updated_at=now()))
        db.commit()
        if claimed.rowcount != 1:
            return False
        lease_until = row.lease_until
        name, scanned = row.name, row.scan
        source_sha = row.source_sha256
        source_key = row.source_key
    diagnostics = ModelDiagnostics(settings, f"data/native-templates/{template_id}/processing/attempt-{attempt}/model-diagnostics")
    try:
        if phase_attempts[phase] > 3:
            raise AppError(422, "template_import_attempt_limit", "本页自动处理恢复次数已达上限，请重试自动解析或换一份 PPT")
        with sessions() as db:
            current = require_template(db, template_id)
            payload = read_source(current, settings)
        if stage == "scanning" or scanned.get("scannerVersion") != SCAN_VERSION:
            scanned = scan(payload, settings)
            validate_named_template(scanned)
            report.update(stage="binding", completedPages=0, recognitions=[])
            report.pop("pendingRepair", None)
            return _checkpoint(sessions, template_id, attempt, status="queued", scan=scanned, bindings=None, active_input=None, report=report)
        if stage == "binding":
            recognitions = list(report.get("recognitions", []))
            index = len(recognitions)
            if index < len(scanned["slides"]):
                context = recognition_context(name, scanned, index)
                pending_repair = report.get("pendingRepair") or {}
                deadline = perf_counter() + max(0, (lease_until - now()).total_seconds() - 30)
                if pending_repair:
                    previous = PageRecognitionChoices.model_validate(pending_repair["previousChoices"])
                    targets = pending_repair["objectIndices"]
                    logger.info("template_object_repair_started template_id=%s page_number=%s object_indices=%s", template_id, index + 1, targets)
                    patch = generate_json(settings, ObjectRecognitionRepair, REPAIR_RECOGNITION, repair_context(context, previous, targets, pending_repair["validation"]), model=settings.llm_model, endpoint=settings.llm_base_url, deadline=deadline, diagnostics=diagnostics)
                    choices = apply_repair(scanned["slides"][index], previous, patch, targets)
                else:
                    logger.info("template_page_recognition_started template_id=%s page_number=%s dynamic_objects=%s fixed_objects=%s", template_id, index + 1, len(context["objects"]), len(context["fixedObjects"]))
                    choices = generate_json(settings, PageRecognitionChoices, RECOGNIZER, context, model=settings.llm_model, endpoint=settings.llm_base_url, deadline=deadline, diagnostics=diagnostics)
                role = context["pageRole"]
                proposed = choices.model_dump(mode="json")
                LocalStorage(settings.data_root).publish(f"data/native-templates/{template_id}/processing/attempt-{attempt}/page-{index + 1}.json", json.dumps(proposed, ensure_ascii=False).encode())
                try:
                    recognition = complete_recognition(scanned["slides"][index], choices)
                    prototype = compile_page(scanned["slides"][index], recognition, role=role)
                    check = validate_bindings(bindings_for_prototypes(template_id, name, source_sha, [prototype]), scanned)
                    if not check["valid"]:
                        raise AppError(422, "template_automatic_binding_invalid", "自动绑定未通过原生对象校验", issues=check["issues"])
                except (AppError, ValidationError) as error:
                    issues = {"code": error.code, "message": error.message, **error.details} if isinstance(error, AppError) else {"code": "template_recognition_schema", "message": "自动绑定配置不符合严格协议", "issues": error.errors(include_input=False, include_context=False, include_url=False)}
                    log_template_failure(template_id, stage, attempt, issues, scanned, page_number=index + 1)
                    targets = repair_scope(scanned["slides"][index], choices, issues)
                    if phase_attempts[phase] < 3 and targets:
                        report["pendingRepair"] = {"previousChoices": proposed, "validation": issues, "objectIndices": targets}
                        return _checkpoint(sessions, template_id, attempt, status="queued", report=report)
                    raise AppError(422, "template_named_binding_failed", f"原第 {index + 1} 页绑定仍未通过校验，模板未启用；命名声明和解析结果已保留", pageNumber=index + 1, role=role, validation=issues) from error
                recognitions.append(recognition.model_dump(mode="json"))
                report.update(recognitions=recognitions, completedPages=len(recognitions))
                report.pop("pendingRepair", None)
            if len(recognitions) == len(scanned["slides"]):
                bindings = compile_bindings(template_id, name, scanned, recognitions)
                check = validate_bindings(bindings, scanned)
                if not check["valid"]:
                    raise AppError(422, "template_automatic_binding_invalid", "自动绑定的模板没有通过完整性校验，请重试自动解析", issues=check["issues"])
                report["stage"] = "rendering"
                return _checkpoint(sessions, template_id, attempt, status="queued", bindings=bindings.model_dump(mode="json"), report=report)
            return _checkpoint(sessions, template_id, attempt, status="queued", report=report)
        if stage != "rendering":
            raise AppError(409, "template_import_stage", "模板处理状态异常，请重新上传")
        with sessions() as db:
            bindings = NativeBindings.model_validate(require_template(db, template_id).bindings)
        check = validate_bindings(bindings, scanned)
        if not check["valid"]:
            raise AppError(422, "template_automatic_binding_invalid", "模板自动校验失败，未发布模板", issues=check["issues"])
        # Preview the original PPTX only. Import does not fill examples or run
        # rendered text-bound checks; actual generation keeps its own checks.
        preview = render_native(payload, settings, len(scanned["slides"]))
        packed = bindings.model_dump(mode="json")
        binding_sha = fingerprint(packed)
        pair_sha = fingerprint({"sourceSha256": source_sha, "bindingsSha256": binding_sha})
        base = f"data/native-templates/{template_id}/packages/{pair_sha}"
        storage = LocalStorage(settings.data_root)
        storage.publish(f"{base}/template.pptx", payload)
        storage.publish(f"{base}/bindings.json", json.dumps(packed, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
        active = {"templateId": template_id, "sourceKey": f"{base}/template.pptx", "sourceSha256": source_sha, "bindingsKey": f"{base}/bindings.json", "bindingsSha256": binding_sha, "packageFingerprint": pair_sha}
        report.update(stage="complete", preview=preview, validation=check)
        # Discard obsolete acceptance results when an older import is retried.
        report.pop("sampleValidation", None)
        report.pop("error", None)
        result = _checkpoint(sessions, template_id, attempt, status="enabled", source_key=active["sourceKey"], active_input=active, bindings=packed, etag=pair_sha, report=report)
        if result:
            logger.info("template_import_completed template_id=%s source_key=%s", template_id, source_key)
        return result
    except Exception as error:
        with sessions() as db:
            current = db.get(NativeTemplate, template_id)
            if current is None or current.status in {"deleted", "cancelled"} or current.import_attempt != attempt:
                logger.info("template_import_stopped template_id=%s attempt=%s", template_id, attempt)
                return False
        code = error.code if isinstance(error, AppError) else "template_import_failed"
        message = error.message if isinstance(error, AppError) else "PPT 自动解析未完成，请重试；上传原件已保留"
        log_template_failure(template_id, stage, attempt, {"code": code, "message": message, "details": error.details if isinstance(error, AppError) else {}}, scanned, level=logging.ERROR)
        logger.error("template_import_failed template_id=%s stage=%s code=%s reason=%r", template_id, stage, code, message, exc_info=not isinstance(error, AppError))
        report.update(resumeStage=stage, error={"code": code, "message": message, "details": error.details if isinstance(error, AppError) else {"exceptionType": type(error).__name__}, **diagnostics.error_details()})
        _checkpoint(sessions, template_id, attempt, status="failed", active_input=None, report=report)
        return False
