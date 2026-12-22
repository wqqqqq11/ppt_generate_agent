"""Linux container readiness without an RPC that blocks during solo worker tasks."""

import json
import logging
import os
from contextlib import contextmanager

from app.core.settings import get_settings

logger = logging.getLogger("ppt_agent.worker.readiness")


@contextmanager
def textbook_worker_readiness(settings):
    from celery.signals import worker_ready, worker_shutting_down

    path = settings.textbook_worker_health_file
    path.unlink(missing_ok=True)

    def clear(**kwargs):
        path.unlink(missing_ok=True)

    def ready(**kwargs):
        # CLI warms the model before Celery starts. This signal also means the
        # consumer has connected to the broker and declared its textbook queue.
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps({"pid": os.getpid(), "queue": "textbook"}), "utf-8")
            temporary.replace(path)
        except OSError:
            logger.exception("textbook_worker_readiness_failed")
            raise
        finally:
            temporary.unlink(missing_ok=True)
        logger.info("textbook_worker_ready queue=textbook")

    worker_ready.connect(ready, weak=False)
    worker_shutting_down.connect(clear, weak=False)
    try:
        yield
    finally:
        worker_ready.disconnect(ready)
        worker_shutting_down.disconnect(clear)
        clear()


def is_ready(settings) -> bool:
    if os.name != "posix":
        return False
    try:
        state = json.loads(settings.textbook_worker_health_file.read_text("utf-8"))
        pid = state.get("pid")
        if type(pid) is not int or pid <= 0 or state.get("queue") != "textbook":
            return False
        # Checking the main process stays responsive while a solo worker is busy
        # generating a lesson; inspect/ping would report a false unhealthy state.
        os.kill(pid, 0)
    except (OSError, ValueError, AttributeError):
        return False
    return True


if __name__ == "__main__":
    raise SystemExit(0 if is_ready(get_settings()) else 1)
