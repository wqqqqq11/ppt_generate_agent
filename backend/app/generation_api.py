import logging

from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy import func, select, update

from app.core.errors import AppError
from app.core.time import now
from app.repositories.models import GenerationJob, Material
from app.schemas.generation import (
    ConfirmOutline,
    RegenerateOutline,
    GenerationRequest,
    GenerationView,
    MaterialView,
    TextbookView,
)
from app.core.identifiers import fingerprint
from app.services.workspace import lock_workspace
from app.services.generation.workflow import create_generation, regenerate_outline
from app.services.model.client import require_model
from app.services.materials.imports import import_material
from app.services.generation.planning import load_native_preflight, needs_native_plan
from app.services.templates.snapshots import load_snapshot
from app.services.textbooks.catalog import textbook_catalog, unit_request_prompt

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
        return [
            generation_view(job)
            for job in db.scalars(
                select(GenerationJob)
                .where(GenerationJob.request["schemaVersion"].as_string() == "0.5.0")
                .order_by(GenerationJob.created_at.desc())
                .limit(20)
            )
        ]

    @router.get("/generations/{job_id}", response_model=GenerationView)
    def job(job_id: str, db=Depends(session)):
        return generation_view(require_job(db, job_id))

    @router.post("/generations/{job_id}/confirm", response_model=GenerationView)
    def confirm(job_id: str, payload: ConfirmOutline, db=Depends(session)):
        job = require_job(db, job_id)
        if not job.plan or fingerprint(job.plan) != payload.planHash:
            raise AppError(409, "plan_changed", "大纲已变化，请重新载入后确认")
        if job.status == "awaiting_confirmation":
            needs_planning = needs_native_plan(job)
            if not needs_planning:
                _, bindings, scanned = load_snapshot(job.template_input, settings)
                load_native_preflight(job, bindings, scanned, settings, db)
            changed = db.execute(
                update(GenerationJob)
                .where(GenerationJob.id == job_id, GenerationJob.status == "awaiting_confirmation", GenerationJob.attempt == job.attempt, GenerationJob.updated_at == job.updated_at)
                .values(
                    status="queued",
                    stage="planning" if needs_planning else "drafting",
                    dispatched_at=None,
                    report=None,
                    updated_at=now(),
                )
            )
            db.commit()
            if changed.rowcount != 1:
                raise AppError(409, "generation_changed", "任务状态已变化，请刷新")
            logger.info(
                "outline_confirmed status=queued", extra={"job_id": job_id, "stage": "planning" if needs_planning else "drafting"}
            )
        elif job.status not in {"queued", "running", "succeeded"}:
            raise AppError(409, "generation_state", "当前任务无法确认大纲")
        db.expire_all()
        return generation_view(require_job(db, job_id))

    @router.post("/generations/{job_id}/regenerate", response_model=GenerationView, status_code=202)
    def regenerate(job_id: str, payload: RegenerateOutline, db=Depends(session)):
        return generation_view(regenerate_outline(db, require_job(db, job_id), payload, settings))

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
        changed = db.execute(
            update(GenerationJob)
            .where(
                GenerationJob.id == job_id,
                GenerationJob.status.in_(["queued", "running", "awaiting_confirmation"]),
            )
            .values(status="cancelled", lease_until=None, updated_at=now())
        )
        db.commit()
        if changed.rowcount == 1:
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
        active = (
            db.scalar(
                select(func.count())
                .select_from(GenerationJob)
                .where(
                    GenerationJob.status.in_(["queued", "running", "awaiting_confirmation"]),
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
