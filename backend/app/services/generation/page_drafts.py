"""Bounded page generation; checkpoint results only in the coordinating thread."""

import logging
from time import perf_counter

from app.core.errors import AppError
from app.schemas.native_planning import NativePageTeachingDraft
from app.services.generation.page_pipeline import run_page_pipeline
from app.services.model.client import generate_json

logger = logging.getLogger("ppt_agent.generation.planning")


def generate_page_draft(plan, context, prompt, settings, job, diagnostics, *, deadline, ensure_active, output_contract=None):
    """Fill one page; the enclosing page pipeline owns its concurrency slot."""
    ensure_active()
    started = perf_counter()
    logger.info("outline_page_request_started page_id=%s", plan["pageId"])
    proposal = generate_json(
        settings, NativePageTeachingDraft, prompt, {**context, "pagePlans": [plan]},
        model=job.model, endpoint=job.endpoint, deadline=deadline, diagnostics=diagnostics,
        reasoning_effort=settings.llm_filling_reasoning_effort or None,
        output_contract=output_contract,
    )
    if proposal.pageId != plan["pageId"]:
        raise AppError(422, "page_plan_mismatch", "教学安排返回了其他页面", pageId=plan["pageId"], actualPageId=proposal.pageId)
    logger.info("outline_page_generated page_id=%s duration_ms=%s", proposal.pageId, round((perf_counter() - started) * 1000))
    return proposal


def generate_page_drafts(plans, context, prompt, settings, job, diagnostics, *, deadline, ensure_active):
    """Draft-only adapter for callers using the shared bounded page scheduler."""
    def generate(plan, child, publish):
        return generate_page_draft(plan, context, prompt, settings, job, child, deadline=deadline, ensure_active=ensure_active)

    for _, proposal in run_page_pipeline(plans, settings, diagnostics, generate, ensure_active=ensure_active, checkpoint=lambda plan, state, stage: None):
        yield proposal
