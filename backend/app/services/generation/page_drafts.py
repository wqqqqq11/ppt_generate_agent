"""Bounded page generation; checkpoint results only in the coordinating thread."""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
import logging
from time import perf_counter

from app.core.errors import AppError
from app.schemas.native_planning import NativePageTeachingDraft
from app.services.model.client import generate_json

logger = logging.getLogger("ppt_agent.generation.planning")


def generate_page_drafts(plans, context, prompt, settings, job, diagnostics, *, deadline, ensure_active):
    """Yield successful pages even when a sibling fails; never share ORM sessions."""
    if not plans:
        return
    workers = min(settings.outline_page_concurrency, len(plans))
    iterator = iter(plans)
    pending = {}
    failure = None

    def generate(plan, child):
        ensure_active()
        started = perf_counter()
        logger.info("outline_page_request_started page_id=%s", plan["pageId"])
        proposal = generate_json(
            settings, NativePageTeachingDraft, prompt, {**context, "pagePlans": [plan]},
            model=job.model, endpoint=job.endpoint, deadline=deadline, diagnostics=child,
            reasoning_effort=settings.llm_filling_reasoning_effort or None,
        )
        if proposal.pageId != plan["pageId"]:
            raise AppError(422, "page_plan_mismatch", "教学安排返回了其他页面", pageId=plan["pageId"], actualPageId=proposal.pageId)
        logger.info("outline_page_generated page_id=%s duration_ms=%s", proposal.pageId, round((perf_counter() - started) * 1000))
        return proposal

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="outline-page") as pool:
        def submit():
            plan = next(iterator, None)
            if plan is None:
                return
            child = diagnostics.child()
            future = pool.submit(copy_context().run, generate, plan, child)
            pending[future] = child

        for _ in range(workers):
            submit()
        while pending:
            completed, _ = wait(pending, timeout=1, return_when=FIRST_COMPLETED)
            ensure_active()
            for future in completed:
                child = pending.pop(future)
                diagnostics.absorb(child)
                try:
                    proposal = future.result()
                except Exception as error:
                    failure = failure or error
                    logger.warning("outline_page_request_failed error_type=%s code=%s", type(error).__name__, getattr(error, "code", "unexpected"))
                else:
                    yield proposal
            if failure is None:
                for _ in completed:
                    submit()
        if failure is not None:
            if isinstance(failure, AppError):
                failure.details.update(diagnostics.error_details())
            raise failure
