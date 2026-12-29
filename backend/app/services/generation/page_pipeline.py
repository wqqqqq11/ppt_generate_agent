"""Bounded page pipelines with acknowledged checkpoints in the caller's thread."""

import copy
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import copy_context
from queue import Empty, Queue
from threading import Event

from app.core.errors import AppError
from app.core.logging import update_log_context

logger = logging.getLogger("ppt_agent.generation.planning")


def run_page_pipeline(plans, settings, diagnostics, process, *, ensure_active, checkpoint):
    """Drain in-flight pages after a page failure, preserving their checkpoints.

    Each worker owns one page through filling, repairs and rendering. It cannot
    continue past a checkpoint until the coordinating thread has persisted it.
    ORM sessions and mutable page state must remain local to the worker.
    """
    if not plans:
        return
    workers = min(settings.outline_page_concurrency, len(plans))
    iterator = iter(plans)
    events: Queue = Queue()
    stopped = Event()
    pending = {}
    failure = None
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="outline-page")

    def execute(plan, child):
        def publish(state, stage):
            if stopped.is_set():
                raise AppError(409, "generation_inactive", "页面流水线已停止，未提交后续结果")
            update_log_context(stage=stage)
            acknowledged: Future = Future()
            events.put(("checkpoint", (plan, copy.deepcopy(state), stage, acknowledged)))
            while not stopped.is_set():
                try:
                    return acknowledged.result(timeout=1)
                except TimeoutError:
                    continue
            raise AppError(409, "generation_inactive", "页面流水线已停止，未提交后续结果")

        if stopped.is_set():
            raise AppError(409, "generation_inactive", "页面流水线已停止，未提交后续结果")
        ensure_active()
        update_log_context(stage="teaching-planning")
        logger.info("outline_page_pipeline_started page_id=%s", plan["pageId"])
        return process(plan, child, publish)

    def submit():
        plan = next(iterator, None)
        if plan is None:
            return
        child = diagnostics.child()
        future = pool.submit(copy_context().run, execute, plan, child)
        pending[future] = (plan, child)
        future.add_done_callback(lambda completed: events.put(("completed", completed)))

    try:
        for _ in range(workers):
            submit()
        while pending:
            ensure_active()
            try:
                kind, payload = events.get(timeout=1)
            except Empty:
                continue
            if kind == "checkpoint":
                plan, state, stage, acknowledged = payload
                try:
                    ensure_active()
                    checkpoint(plan, state, stage)
                except Exception as error:
                    acknowledged.set_exception(error)
                    raise
                acknowledged.set_result(None)
                continue
            future = payload
            plan, child = pending.pop(future)
            diagnostics.absorb(child)
            try:
                result = future.result()
            except Exception as error:
                if isinstance(error, AppError):
                    error.details.setdefault("pageId", plan["pageId"])
                failure = failure or error
                logger.warning(
                    "outline_page_pipeline_failed page_id=%s error_type=%s code=%s",
                    plan["pageId"], type(error).__name__, getattr(error, "code", "unexpected"),
                    exc_info=not isinstance(error, AppError),
                )
            else:
                logger.info("outline_page_pipeline_completed page_id=%s", plan["pageId"])
                yield plan, result
            if failure is None:
                submit()
        if failure is not None:
            if isinstance(failure, AppError):
                failure.details.update(diagnostics.error_details())
            raise failure
    finally:
        # Release workers awaiting an acknowledgement if persistence, activity
        # checks or the consumer fail. Waiting for network/render calls mirrors
        # the existing bounded executor; no worker writes after this point.
        stopped.set()
        pool.shutdown(wait=True, cancel_futures=True)
        for _, child in pending.values():
            diagnostics.absorb(child)
