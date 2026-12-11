from datetime import timedelta

from celery import Celery
from sqlalchemy import and_, or_, select

from app.core.settings import get_settings
from app.core.time import now
from app.repositories.database import make_engine, make_sessions
from app.repositories.models import ExportJob, Outbox
from app.services.exports import run_export

settings = get_settings()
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
    task_routes={"courseware.export": {"queue": "export"}},
)


@celery_app.task(name="courseware.export")
def export_task(job_id: str):
    engine = make_engine(settings)
    try:
        run_export(job_id, settings, make_sessions(engine))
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
            message.sent_at = now()
        db.commit()
