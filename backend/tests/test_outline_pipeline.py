"""Offline regression cases for page scheduling and recoverable checkpoints."""

from copy import deepcopy
from threading import Barrier, Event, Lock, get_ident

import pytest

from app.core.errors import AppError
from app.core.settings import Settings
from app.services.generation import page_pipeline
from app.services.generation.planning import PAGE_STATE_FIELDS, _merge_page_checkpoint, _page_state
from app.services.model.diagnostics import ModelDiagnostics


@pytest.mark.parametrize("concurrency", [1, 2, 4])
def test_page_slots_cover_filling_repairs_and_rendering_with_coordinator_checkpoints(tmp_path, concurrency):
    settings = Settings(_env_file=None, data_root=tmp_path, outline_page_concurrency=concurrency)
    diagnostics = ModelDiagnostics(settings, "data/diagnostics/pipeline")
    coordinator = get_ident()
    barrier, lock = Barrier(concurrency), Lock()
    active, peak = 0, 0
    checkpoints, committed = [], set()
    plans = [{"pageId": f"p{index}"} for index in range(1, 9)]

    def process(plan, child, publish):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            assert get_ident() != coordinator
            child.records.append({"pageId": plan["pageId"]})
            for stage in ("teaching-planning", "outline-repair", "outline-rendering", "outline-validation"):
                # Every stage must be runnable in all configured page slots.
                barrier.wait(timeout=5)
                state = {"pageId": plan["pageId"], "stage": stage}
                publish(state, stage)
                assert (plan["pageId"], stage) in committed
                state["stage"] = "worker-mutated-after-commit"
            return plan["pageId"]
        finally:
            with lock:
                active -= 1

    def checkpoint(plan, state, stage):
        assert get_ident() == coordinator
        committed.add((plan["pageId"], stage))
        checkpoints.append(state)

    results = list(page_pipeline.run_page_pipeline(plans, settings, diagnostics, process, ensure_active=lambda: None, checkpoint=checkpoint))
    assert peak == concurrency
    assert {result for _, result in results} == {plan["pageId"] for plan in plans}
    assert len(checkpoints) == 32
    assert all(state["stage"] != "worker-mutated-after-commit" for state in checkpoints)
    assert {record["pageId"] for record in diagnostics.records} == {plan["pageId"] for plan in plans}


def test_one_page_can_finish_rendering_while_a_sibling_is_still_filling(tmp_path):
    settings = Settings(_env_file=None, data_root=tmp_path, outline_page_concurrency=2)
    diagnostics = ModelDiagnostics(settings, "data/diagnostics/overlap")
    filling_started, first_saved = Event(), Event()
    order = []

    def process(plan, child, publish):
        if plan["pageId"] == "p2":
            filling_started.set()
            assert first_saved.wait(timeout=5)
        else:
            assert filling_started.wait(timeout=5)
            publish({}, "outline-repair")
            publish({}, "outline-rendering")
        publish({}, "outline-validation")
        return plan["pageId"]

    def checkpoint(plan, state, stage):
        order.append((plan["pageId"], stage))
        if plan["pageId"] == "p1" and stage == "outline-validation":
            first_saved.set()

    list(page_pipeline.run_page_pipeline([{"pageId": "p1"}, {"pageId": "p2"}], settings, diagnostics, process, ensure_active=lambda: None, checkpoint=checkpoint))
    assert order == [("p1", "outline-repair"), ("p1", "outline-rendering"), ("p1", "outline-validation"), ("p2", "outline-validation")]


def test_failed_page_stops_new_work_but_drains_and_saves_inflight_success(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, data_root=tmp_path, outline_page_concurrency=2)
    diagnostics = ModelDiagnostics(settings, "data/diagnostics/failure")
    barrier, failure_observed = Barrier(2), Event()
    calls, saved, results = [], [], []

    def failure_logged(*args, **kwargs):
        failure_observed.set()

    monkeypatch.setattr(page_pipeline.logger, "warning", failure_logged)

    def process(plan, child, publish):
        calls.append(plan["pageId"])
        child.records.append({"pageId": plan["pageId"]})
        barrier.wait(timeout=5)
        if plan["pageId"] == "p1":
            publish({"draft": "preserved"}, "teaching-planning")
            raise AppError(422, "native_capacity", "fixture capacity failure")
        assert failure_observed.wait(timeout=5)
        publish({"validated": True}, "outline-validation")
        return plan["pageId"]

    def checkpoint(plan, state, stage):
        saved.append((plan["pageId"], state, stage))

    plans = [{"pageId": f"p{index}"} for index in range(1, 4)]
    with pytest.raises(AppError) as failure:
        for _, result in page_pipeline.run_page_pipeline(plans, settings, diagnostics, process, ensure_active=lambda: None, checkpoint=checkpoint):
            results.append(result)
    assert failure.value.code == "native_capacity"
    assert set(calls) == {"p1", "p2"}
    assert results == ["p2"]
    assert ("p1", {"draft": "preserved"}, "teaching-planning") in saved
    assert ("p2", {"validated": True}, "outline-validation") in saved
    assert len(failure.value.details["schemaDiagnostics"]) == 2


@pytest.mark.parametrize("cancelled", [False, True])
def test_persistence_failure_or_cancellation_releases_waiting_workers(tmp_path, cancelled):
    settings = Settings(_env_file=None, data_root=tmp_path, outline_page_concurrency=2)
    diagnostics = ModelDiagnostics(settings, "data/diagnostics/checkpoint-abort")
    barrier, inactive = Barrier(2), Event()
    persisted = []

    def ensure_active():
        if inactive.is_set():
            raise AppError(409, "generation_inactive", "fixture cancelled")

    def process(plan, child, publish):
        child.records.append({"pageId": plan["pageId"]})
        barrier.wait(timeout=5)
        publish({}, "teaching-planning")
        if cancelled:
            inactive.set()
        publish({}, "outline-rendering")
        pytest.fail("The renderer must not start after a rejected checkpoint")

    def checkpoint(plan, state, stage):
        if cancelled:
            persisted.append(stage)
        else:
            raise AppError(503, "checkpoint_unavailable", "fixture storage failure")

    with pytest.raises(AppError) as failure:
        list(page_pipeline.run_page_pipeline([{"pageId": "p1"}, {"pageId": "p2"}], settings, diagnostics, process, ensure_active=ensure_active, checkpoint=checkpoint))
    assert failure.value.code == ("generation_inactive" if cancelled else "checkpoint_unavailable")
    assert "outline-rendering" not in persisted
    assert len(diagnostics.records) == 2


def test_page_snapshots_cannot_overwrite_sibling_results_or_active_repairs():
    state = {field: {} for field in PAGE_STATE_FIELDS}
    state["drafts"] = {"p1": {"content": ["one"]}, "p2": {"content": ["two"]}}
    state["failures"] = []
    first, second = _page_state(state, "p1"), _page_state(state, "p2")
    first["drafts"]["p1"]["content"][0] = "repaired"
    assert state["drafts"]["p1"]["content"] == ["one"]
    first["repairing"] = {"pageId": "p1", "pageNumber": 1}
    second["repairing"] = {"pageId": "p2", "pageNumber": 2}
    _merge_page_checkpoint(state, "p1", deepcopy(first))
    _merge_page_checkpoint(state, "p2", deepcopy(second))
    assert state["drafts"]["p1"]["content"] == ["repaired"]
    assert set(state["repairingPages"]) == {"p1", "p2"}
    first.pop("repairing")
    first["pages"]["p1"] = {"validated": True}
    first["layoutValidation"]["p1"] = {"blueprintHash": "first"}
    _merge_page_checkpoint(state, "p1", deepcopy(first))
    _merge_page_checkpoint(state, "p2", deepcopy(second))
    assert state["pages"]["p1"] == {"validated": True}
    assert state["layoutValidation"]["p1"] == {"blueprintHash": "first"}
    assert state["repairing"] == {"pageId": "p2", "pageNumber": 2}
