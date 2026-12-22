import logging
from datetime import timedelta

from celery import Celery
from celery.signals import worker_ready
from sqlalchemy import and_, or_, select

from app.core.logging import configure_logging
from app.core.settings import get_settings
from app.core.time import now
from app.repositories.database import make_engine, make_sessions
from app.repositories.models import GenerationJob, NativeTemplate
from app.services.generation.workflow import run_generation
from app.services.templates.imports import run_template_import

settings = get_settings()
configure_logging()
logger = logging.getLogger("ppt_agent.outbox")
celery_app = Celery("courseware", broker=settings.redis_url)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_ignore_result=True,
    worker_prefetch_multiplier=1,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_time_limit=settings.generation_lease_seconds - 10,
    broker_connection_retry_on_startup=True,
    broker_transport_options={"visibility_timeout": settings.generation_lease_seconds * 2},
    task_routes={
        "courseware.generate": {"queue": "generation"},
        "courseware.template-import": {"queue": "generation"},
    },
)


@worker_ready.connect
def log_worker_ready(**kwargs):
    logging.getLogger("ppt_agent.worker").info("service_logging_ready service=worker level=INFO")


@celery_app.task(name="courseware.generate", time_limit=settings.generation_lease_seconds - 10)
def generation_task(job_id: str):
    engine = make_engine(settings)
    try:
        run_generation(job_id, settings, make_sessions(engine))
    finally:
        engine.dispose()


@celery_app.task(name="courseware.template-import", time_limit=settings.generation_lease_seconds - 10)
def template_import_task(template_id: str):
    engine = make_engine(settings)
    try:
        run_template_import(template_id, settings, make_sessions(engine))
    finally:
        engine.dispose()


def dispatch_outbox(sessions):
    # This loop is independent of Celery. Re-sending after lost acknowledgement is safe.
    with sessions() as db:
        imports = db.scalars(select(NativeTemplate).where(or_(
            and_(NativeTemplate.status == "queued", or_(NativeTemplate.dispatched_at.is_(None), NativeTemplate.dispatched_at < now() - timedelta(seconds=30))),
            and_(NativeTemplate.status == "processing", NativeTemplate.lease_until < now(), or_(NativeTemplate.dispatched_at.is_(None), NativeTemplate.dispatched_at < now() - timedelta(seconds=30))),
        )).order_by(NativeTemplate.created_at).limit(10).with_for_update(skip_locked=True)).all()
        for template in imports:
            template_import_task.apply_async(args=[template.id], queue="generation", retry=False)
            template.dispatched_at = now()
            logger.info("task_dispatched queue=generation kind=template-import template_id=%s", template.id)
        db.commit()
    # The persisted job is also its delivery record; claiming the lease makes duplicates safe.
    with sessions() as db:
        jobs = db.scalars(
            select(GenerationJob)
            .where(GenerationJob.request["schemaVersion"].as_string() == "0.5.0")
            .where(
                or_(
                    and_(
                        GenerationJob.status == "queued",
                        or_(
                            GenerationJob.dispatched_at.is_(None),
                            GenerationJob.dispatched_at < now() - timedelta(seconds=30),
                        ),
                    ),
                    and_(GenerationJob.status == "running", GenerationJob.lease_until < now()),
                )
            )
            .order_by(GenerationJob.created_at)
            .limit(10)
            .with_for_update(skip_locked=True)
        ).all()
        for job in jobs:
            queue = "textbook" if job.request.get("textbook") else "generation"
            generation_task.apply_async(args=[job.id], queue=queue, retry=False)
            logger.info(
                "task_dispatched queue=%s", queue, extra={"job_id": job.id, "stage": job.stage}
            )
            job.dispatched_at = now()
        db.commit()
