import logging
from datetime import timedelta

from celery import Celery
from celery.signals import worker_ready
from sqlalchemy import and_, or_, select

from app.core.logging import configure_logging
from app.core.settings import get_settings
from app.core.time import now
from app.repositories.database import make_engine, make_sessions
from app.repositories.models import ExportJob, GenerationJob, Outbox
from app.services.exports import run_export
from app.services.generation import run_generation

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
    task_time_limit=settings.export_lease_seconds - 10,
    broker_connection_retry_on_startup=True,
    broker_transport_options={"visibility_timeout": settings.export_lease_seconds * 2},
    task_routes={
        "courseware.export": {"queue": "export"},
        "courseware.generate": {"queue": "generation"},
    },
)


@worker_ready.connect
def log_worker_ready(**kwargs):
    logging.getLogger("ppt_agent.worker").info("service_logging_ready service=worker level=INFO")


@celery_app.task(name="courseware.export")
def export_task(job_id: str):
    engine = make_engine(settings)
    try:
        run_export(job_id, settings, make_sessions(engine))
    finally:
        engine.dispose()


@celery_app.task(name="courseware.generate", time_limit=settings.generation_lease_seconds - 10)
def generation_task(job_id: str):
    engine = make_engine(settings)
    try:
        run_generation(job_id, settings, make_sessions(engine))
    finally:
        engine.dispose()


def dispatch_outbox(config, sessions):
    # This loop is independent of Celery. Re-sending after lost acknowledgement is safe.
    with sessions() as db:
        messages = db.scalars(
            select(Outbox)
            .join(ExportJob, ExportJob.id == Outbox.export_id)
            .where(
                or_(
                    and_(
                        ExportJob.status == "queued",
                        or_(
                            Outbox.sent_at.is_(None), Outbox.sent_at < now() - timedelta(seconds=30)
                        ),
                    ),
                    and_(ExportJob.status == "running", ExportJob.lease_until < now()),
                )
            )
            .order_by(Outbox.created_at)
            .limit(20)
            .with_for_update(skip_locked=True)
        ).all()
        for message in messages:
            export_task.apply_async(args=[message.export_id], queue="export", retry=False)
            logger.info("task_dispatched queue=export", extra={"job_id": message.export_id})
            message.sent_at = now()
        db.commit()
    # The persisted job is also its delivery record; claiming the lease makes duplicates safe.
    with sessions() as db:
        jobs = db.scalars(
            select(GenerationJob)
            .where(GenerationJob.request["schemaVersion"].as_string() == "0.4.0")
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
