import logging

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import FileResponse
from pydantic import ValidationError
from sqlalchemy import func, select, update

from app.core.errors import AppError
from app.core.time import now
from app.prompts.outline import unit_request_prompt
from app.repositories.models import Asset, AssetGenerationTask, GenerationJob, GenerationMaterial, Material
from app.schemas.generation import (
    ConfirmOutline,
    RegenerateOutline,
    ResumeGeneration,
    GenerationRequest,
    GenerationView,
    MaterialView,
    TextbookView,
)
from app.core.identifiers import fingerprint
from app.services.workspace import lock_workspace
from app.services.generation.workflow import create_generation, regenerate_outline, resume_cancelled_generation
from app.services.model.client import require_model
from app.services.materials.imports import import_material
from app.services.generation.planning import load_native_preflight, needs_native_plan, require_current_planning
from app.services.generation.media import pending_media
from app.services.materials.generation import ensure_material_tasks, resume_task, task_views, _remote_id
from app.services.materials.mcp import AssetMCP
from app.core.storage import LocalStorage
from app.services.templates.snapshots import load_snapshot
from app.services.textbooks.catalog import textbook_catalog

logger = logging.getLogger("ppt_agent.generation.api")


def generation_view(job):
    if job.request.get("schemaVersion") != "0.5.0":
        raise AppError(
            409, "generation_schema_unsupported", "该任务使用已停用的模板配置，请新建生成任务"
        )
    request = GenerationRequest.model_validate(job.request)
    if request.textbook:
        request.prompt = unit_request_prompt(request.prompt.partition("。")[0])
    return GenerationView(
        id=job.id,
        status=job.status,
        stage=job.stage,
        attempt=job.attempt,
        prompt=request.prompt,
        request=request,
        model=job.model,
        plan=job.plan,
        planHash=fingerprint(job.plan) if job.plan else None,
        deckId=job.deck_id,
        errorCode=job.error_code,
        report=job.report,
    )


def material_view(material):
    return MaterialView(
        id=material.id,
        filename=material.filename,
        status=material.status,
        report=material.parsed["report"],
        blocks=material.parsed["blocks"],
    )


def generation_router(settings, sessions):
    router = APIRouter(prefix="/api")

    def session():
        with sessions() as db:
            yield db

    def require_job(db, job_id):
        job = db.get(GenerationJob, job_id)
        if job is None:
            raise AppError(404, "generation_missing", "生成任务不存在")
        if job.request.get("schemaVersion") != "0.5.0":
            raise AppError(
                409, "generation_schema_unsupported", "该任务使用已停用的结构，请新建任务"
            )
        return job

    @router.get("/generation/config")
    def config():
        try:
            require_model(settings)
            ready = True
        except AppError:
            ready = False
        return {
            "configured": ready,
            "model": settings.llm_model if ready else None,
            "maxUploadBytes": settings.material_max_bytes,
        }

    @router.get("/textbooks", response_model=list[TextbookView])
    def textbooks(db=Depends(session)):
        return textbook_catalog(db, settings)

    @router.post("/materials", response_model=MaterialView, status_code=201)
    def upload(file: UploadFile = File(...), db=Depends(session)):
        payload = file.file.read(settings.material_max_bytes + 1)
        return material_view(import_material(file.filename or "material", payload, settings, db))

    @router.get("/materials/{material_id}", response_model=MaterialView)
    def material(material_id: str, db=Depends(session)):
        item = db.get(Material, material_id)
        if item is None:
            raise AppError(404, "material_missing", "资料不存在")
        return material_view(item)

    @router.post("/generations", response_model=GenerationView, status_code=202)
    def create(payload: GenerationRequest, db=Depends(session)):
        return generation_view(create_generation(db, payload, settings))

    @router.get("/generations", response_model=list[GenerationView])
    def jobs(db=Depends(session)):
        result = []
        for job in db.scalars(
            select(GenerationJob)
            .where(GenerationJob.request["schemaVersion"].as_string() == "0.5.0")
            .order_by(GenerationJob.created_at.desc())
            .limit(20)
        ):
            try:
                view = generation_view(job)
            except ValidationError as error:
                issues = error.errors(include_input=False, include_context=False, include_url=False)
                logger.warning(
                    "generation_history_validation_failed job_id=%s error_count=%s issues=%s",
                    job.id,
                    error.error_count(),
                    [{"path": list(issue["loc"]), "type": issue["type"]} for issue in issues[:10]],
                    extra={"job_id": job.id},
                )
                continue
            result.append(view)
        return result

    @router.get("/generations/{job_id}", response_model=GenerationView)
    def job(job_id: str, db=Depends(session)):
        return generation_view(require_job(db, job_id))

    @router.post("/generations/{job_id}/confirm", response_model=GenerationView)
    def confirm(job_id: str, payload: ConfirmOutline, db=Depends(session)):
        job = require_job(db, job_id)
        job = db.scalar(select(GenerationJob).where(GenerationJob.id == job_id).with_for_update().execution_options(populate_existing=True))
        if not job.plan or fingerprint(job.plan) != payload.planHash:
            raise AppError(409, "plan_changed", "大纲已变化，请重新载入后确认")
        if job.status == "awaiting_confirmation":
            require_current_planning(job.native_planning)
            needs_planning = needs_native_plan(job)
            pending = []
            configured, views = bool(settings.asset_mcp_url), []
            if not needs_planning:
                _, bindings, scanned = load_snapshot(job.template_input, settings)
                _, preflight = load_native_preflight(job, bindings, scanned, settings, db, require_assets=False)
                pending = pending_media(preflight)
                if pending:
                    configured = ensure_material_tasks(db, job, preflight, settings)
                    views = task_views(db, job_id)
            next_status = "awaiting_assets" if pending else "queued"
            next_stage = "materials" if pending else "planning" if needs_planning else "drafting"
            changed = db.execute(
                update(GenerationJob)
                .where(GenerationJob.id == job_id, GenerationJob.status == "awaiting_confirmation", GenerationJob.attempt == job.attempt, GenerationJob.updated_at == job.updated_at)
                .values(
                    status=next_status,
                    stage=next_stage,
                    dispatched_at=None,
                    report={**(job.report or {}), "message": "大纲已确认，素材任务已加入后台队列" if configured else "大纲已确认，素材需求已保存；素材服务尚未配置", "outlineConfirmed": True, "materialsReady": False, "pendingMedia": pending, "materialTasks": views, "materialServiceConfigured": configured} if pending else None,
                    updated_at=now(),
                )
            )
            db.commit()
            if changed.rowcount != 1:
                raise AppError(409, "generation_changed", "任务状态已变化，请刷新")
            logger.info(
                "outline_confirmed status=%s", next_status, extra={"job_id": job_id, "stage": next_stage}
            )
        elif job.status not in {"queued", "running", "succeeded", "awaiting_assets", "awaiting_assembly"}:
            raise AppError(409, "generation_state", "当前任务无法确认大纲")
        db.expire_all()
        return generation_view(require_job(db, job_id))

    @router.get("/generations/{job_id}/materials")
    def material_tasks(job_id: str, db=Depends(session)):
        require_job(db, job_id)
        return task_views(db, job_id)

    def require_linked_task(db, job_id, task_id):
        require_job(db, job_id)
        link = db.scalar(select(GenerationMaterial).where(GenerationMaterial.job_id == job_id, GenerationMaterial.task_id == task_id).limit(1))
        if link is None:
            raise AppError(404, "asset_task_missing", "素材任务不属于此课件")
        task = db.scalar(select(AssetGenerationTask).where(AssetGenerationTask.id == task_id).with_for_update())
        if task is None:
            raise AppError(404, "asset_task_missing", "素材任务记录缺失，课件需求仍保留")
        return task

    @router.post("/generations/{job_id}/materials/{task_id}/resume")
    def resume_material(job_id: str, task_id: str, regenerate: bool = False, db=Depends(session)):
        task = require_linked_task(db, job_id, task_id)
        resume_task(db, task, settings, regenerate=regenerate)
        db.commit()
        return task_views(db, job_id)

    @router.post("/generations/{job_id}/materials/{task_id}/attach")
    def attach_material_job(job_id: str, task_id: str, remoteJobId: str, db=Depends(session)):
        task = require_linked_task(db, job_id, task_id)
        if task.status != "submission_unknown" or task.remote_job_id:
            raise AppError(409, "asset_task_state", "只有提交结果未知的任务可以关联已确认的远端任务")
        remote_id = _remote_id(remoteJobId)
        other = db.scalar(select(AssetGenerationTask.id).where(AssetGenerationTask.service_url == task.service_url, AssetGenerationTask.remote_job_id == remote_id))
        if other:
            raise AppError(409, "asset_job_linked", "该远端任务已关联其他素材请求")
        with AssetMCP(settings, task.service_url) as client:
            result = client.call("get_job_status", {"job_id": remote_id})
        if result.get("status") not in {"queued", "processing", "completed", "failed"}:
            raise AppError(409, "asset_status", "远端任务状态无法确认")
        task.remote_job_id, task.status = remote_id, "queued"
        task.progress = {**task.progress, "manuallyAttachedAt": now().isoformat(), "status": result["status"]}
        task.error, task.failures = None, 0
        task.lease_token, task.lease_until, task.dispatched_at = None, None, None
        task.next_poll_at = now()
        db.commit()
        return task_views(db, job_id)

    @router.get("/generations/{job_id}/materials/{task_id}/file")
    def material_file(job_id: str, task_id: str, db=Depends(session)):
        task = require_linked_task(db, job_id, task_id)
        asset = db.get(Asset, task.asset_id) if task.asset_id else None
        if task.status != "succeeded" or asset is None:
            raise AppError(409, "asset_not_ready", "素材尚未完整取回")
        path = LocalStorage(settings.data_root).path(asset.storage_key)
        if not path.is_file():
            raise AppError(409, "asset_file_missing", "受管素材文件缺失，原任务记录仍保留")
        return FileResponse(path, media_type=asset.media_type, filename=f"{task.kind}-{task.id}{path.suffix}")

    @router.post("/generations/{job_id}/regenerate", response_model=GenerationView, status_code=202)
    def regenerate(job_id: str, payload: RegenerateOutline, db=Depends(session)):
        return generation_view(regenerate_outline(db, require_job(db, job_id), payload, settings))

    @router.post("/generations/{job_id}/resume", response_model=GenerationView, status_code=202)
    def resume_generation(job_id: str, payload: ResumeGeneration, db=Depends(session)):
        return generation_view(resume_cancelled_generation(db, job_id, payload, settings))

    @router.get("/decks/{deck_id}/generation", response_model=GenerationView)
    def deck_generation(deck_id: str, db=Depends(session)):
        from app.services.workspace import get_deck
        get_deck(db, deck_id)
        source = db.scalar(select(GenerationJob).where(GenerationJob.deck_id == deck_id, GenerationJob.status == "succeeded").order_by(GenerationJob.created_at.desc()).limit(1))
        if source is None:
            raise AppError(404, "outline_missing", "此课件没有可重新生成的已确认大纲")
        return generation_view(source)

    @router.post("/generations/{job_id}/cancel", response_model=GenerationView)
    def cancel(job_id: str, db=Depends(session)):
        require_job(db, job_id)
        job = db.scalar(select(GenerationJob).where(GenerationJob.id == job_id).with_for_update().execution_options(populate_existing=True))
        changed = job.status in {"queued", "running", "awaiting_confirmation", "awaiting_assets", "awaiting_assembly"}
        if changed:
            cancellation = {"status": job.status, "stage": job.stage, "outlineConfirmed": bool(job.plan and not needs_native_plan(job) and job.status != "awaiting_confirmation"), "planHash": fingerprint(job.plan) if job.plan else None, "cancelledAt": now().isoformat()}
            job.report = {**(job.report or {}), "cancelledFrom": cancellation, "message": "任务已取消，大纲、规划检查点和已取得素材已保留"}
            job.status, job.lease_until, job.dispatched_at, job.updated_at = "cancelled", None, None, now()
        db.commit()
        if changed:
            logger.info("generation_cancelled", extra={"job_id": job_id})
        db.expire_all()
        return generation_view(require_job(db, job_id))

    @router.post("/generations/{job_id}/retry", response_model=GenerationView)
    def retry(job_id: str, db=Depends(session)):
        require_model(settings)
        lock_workspace(db)
        job = require_job(db, job_id)
        if job.status != "failed" or job.attempt >= 6:
            raise AppError(409, "generation_state", "当前任务无法重试，请重新创建生成需求")
        require_current_planning(job.native_planning)
        active = (
            db.scalar(
                select(func.count())
                .select_from(GenerationJob)
                .where(
                    GenerationJob.status.in_(["queued", "running", "awaiting_confirmation", "awaiting_assets", "awaiting_assembly"]),
                    GenerationJob.request["schemaVersion"].as_string() == "0.5.0",
                )
            )
            or 0
        )
        if active >= settings.max_active_generations:
            raise AppError(429, "generation_quota", "请先完成或取消已有生成任务")
        db.execute(
            update(GenerationJob)
            .where(GenerationJob.id == job_id, GenerationJob.status == "failed")
            .values(
                status="queued", stage="planning" if needs_native_plan(job) else "drafting", dispatched_at=None, error_code=None, report=None, updated_at=now()
            )
        )
        db.commit()
        logger.info(
            "generation_retry_queued job_id=%s stage=%s previous_attempt=%s",
            job_id,
            job.stage,
            job.attempt,
            extra={"job_id": job_id, "stage": job.stage, "job_attempt": job.attempt},
        )
        db.expire_all()
        return generation_view(require_job(db, job_id))

    return router
