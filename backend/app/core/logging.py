"""Application-only console logging with task correlation and no HTTP payloads."""

import logging
import sys
from contextvars import ContextVar
from functools import wraps

_context: ContextVar[dict | None] = ContextVar("task_log_context", default=None)


class ConsoleHandler(logging.StreamHandler):
    ppt_agent_console = True


class TaskContextFilter(logging.Filter):
    def filter(self, record):
        context = _context.get() or {}
        record.job_id = getattr(record, "job_id", context.get("job_id", "-"))
        record.job_attempt = getattr(record, "job_attempt", context.get("attempt", "-"))
        record.stage = getattr(record, "stage", context.get("stage", "-"))
        return True


def configure_logging():
    logger = logging.getLogger("ppt_agent")
    if not any(getattr(handler, "ppt_agent_console", False) for handler in logger.handlers):
        handler = ConsoleHandler(sys.stdout)
        handler.addFilter(TaskContextFilter())
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s %(name)s job_id=%(job_id)s "
                "attempt=%(job_attempt)s stage=%(stage)s %(message)s"
            )
        )
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def update_log_context(**fields):
    _context.set({**(_context.get() or {}), **fields})


def log_job(function):
    @wraps(function)
    def wrapped(job_id, *args, **kwargs):
        token = _context.set({"job_id": job_id})
        try:
            return function(job_id, *args, **kwargs)
        finally:
            _context.reset(token)

    return wrapped
