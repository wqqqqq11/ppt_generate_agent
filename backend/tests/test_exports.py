import io
from datetime import timedelta

from pptx import Presentation

from app.core.time import now
from app.repositories.models import ExportJob
from app.services.exports import claim_export, px_to_emu, run_export


def queue(client, doc):
    response = client.post(
        f"/api/decks/{doc['docId']}/exports",
        json={"revision": doc["revision"], "idempotencyKey": "export-case", "acceptLossy": True},
    )
    assert response.status_code == 202
    return response.json()["id"]


def test_unit_conversion():
    assert px_to_emu(100) == 952500
    assert px_to_emu(1280) == 12192000


def test_lease_fencing_and_cancel(client, doc, environment):
    app, settings = environment
    job_id = queue(client, doc)
    assert claim_export(job_id, settings, app.state.sessions) == 1
    assert claim_export(job_id, settings, app.state.sessions) is None
    with app.state.sessions() as db:
        job = db.get(ExportJob, job_id)
        job.lease_until = now() - timedelta(seconds=1)
        db.commit()
    assert claim_export(job_id, settings, app.state.sessions) == 2
    client.post(f"/api/exports/{job_id}/cancel", json={})
    assert claim_export(job_id, settings, app.state.sessions) is None


def test_real_browser_native_export(client, doc, environment, application_logs):
    app, settings = environment
    job_id = queue(client, doc)
    assert run_export(job_id, settings, app.state.sessions)
    job = client.get(f"/api/exports/{job_id}").json()
    assert job["status"] == "succeeded"
    assert job["report"]["targetSoftwareCheck"] == "not-verified"
    assert any(e["mode"] == "lossy" and e["type"] == "formula" for e in job["report"]["elements"])
    file = client.get(f"/api/exports/{job_id}/download")
    assert file.status_code == 200
    prs = Presentation(io.BytesIO(file.content))
    assert len(prs.slides) == 5
    assert prs.slide_width == 12192000
    assert any(shape.has_table for slide in prs.slides for shape in slide.shapes)
    texts = [shape.text for slide in prs.slides for shape in slide.shapes if shape.has_text_frame]
    assert any("勾股定理" in text for text in texts)
    assert "参考解答" in prs.slides[4].notes_slide.notes_text_frame.text
    events = [record.getMessage().split()[0] for record in application_logs.records]
    assert all(
        event in events
        for event in [
            "export_queued",
            "export_started",
            "export_layout_passed",
            "pptx_build_completed",
            "export_succeeded",
        ]
    )
    assert all(
        record.job_id == job_id
        for record in application_logs.records
        if record.name.startswith("ppt_agent")
    )


def test_overflow_blocks_artifact(client, doc, environment):
    app, settings = environment
    element = doc["pages"][0]["elements"][1]
    response = client.post(
        f"/api/decks/{doc['docId']}/commands",
        json={
            "baseRevision": 1,
            "idempotencyKey": "overflow-change",
            "reason": "长标题",
            "operations": [
                {
                    "op": "replaceText",
                    "elementId": element["id"],
                    "blocks": [
                        {"id": element["blocks"][0]["id"], "runs": [{"text": "长标题内容" * 150}]}
                    ],
                }
            ],
        },
    )
    assert response.status_code == 200
    updated = response.json()
    job_id = queue(client, updated)
    assert not run_export(job_id, settings, app.state.sessions)
    result = client.get(f"/api/exports/{job_id}").json()
    assert result["errorCode"] == "layout_invalid"
    assert client.get(f"/api/exports/{job_id}/download").status_code == 409
