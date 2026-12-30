import io
import base64
import json
from datetime import timedelta
from types import SimpleNamespace

from docx import Document
from PIL import Image
import pytest
import httpx

from app.core.errors import AppError
from app.core.identifiers import fingerprint
from app.core.storage import LocalStorage
from app.core.time import now
from app.repositories.models import AssetGenerationTask, GenerationJob, GenerationMaterial
from app.schemas.generation import PlannedMedia
from app.services.materials import generation as asset_jobs
from app.services.materials.mcp import AssetMCP


@pytest.mark.parametrize("ratio,expected", [
    ("140:79", "16:9"), ("21:9", "21:9"), ("4:3", "4:3"),
    ("100:101", "1:1"), ("74:100", "3:4"), ("79:140", "9:16"),
])
def test_video_ratio_uses_nearest_supported_frame(ratio, expected):
    assert asset_jobs.nearest_video_aspect_ratio(ratio) == expected


@pytest.mark.parametrize("ratio", ["0:1", "-1:2", "1:0", "invalid"])
def test_invalid_video_ratio_reports_a_specific_error(ratio):
    with pytest.raises(AppError) as invalid:
        asset_jobs.nearest_video_aspect_ratio(ratio)
    assert invalid.value.code == "asset_video_aspect_ratio"


def test_supported_auto_video_ratio_is_preserved():
    arguments = {"aspect_ratio": "auto", "seed": 42}
    assert asset_jobs._video_arguments(arguments) == arguments


def test_video_request_preserves_native_geometry_and_uses_stable_supported_ratio():
    requirement = PlannedMedia(kind="video", slotId="slot_2", objectId="2", sourceIndex=0, purpose="观察场景", content="A garden", style="illustration", targetDurationSeconds=5)
    frame = {"x": 10, "y": 20, "w": 140, "h": 79}
    blueprint = SimpleNamespace(prototype=SimpleNamespace(slots=[SimpleNamespace(id="slot_2", media=None)]), regions={"slot_2": {"frameEmu": frame}})
    tool, arguments = asset_jobs.request_for(requirement, blueprint, SimpleNamespace())
    assert tool == "generate_video" and arguments["aspect_ratio"] == "16:9"
    assert frame == {"x": 10, "y": 20, "w": 140, "h": 79}
    assert asset_jobs.request_for(requirement, blueprint, SimpleNamespace()) == (tool, arguments)


def test_native_docx_upload_and_partial_review(client, environment):
    app, settings = environment
    source = Document()
    source.add_paragraph("What's your name? My name is Amy.")
    table = source.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Question"
    table.cell(0, 1).text = "Answer"
    table.cell(1, 0).text = "What's your name?"
    table.cell(1, 1).text = "My name is Amy."
    picture = io.BytesIO()
    Image.new("RGB", (32, 32), "green").save(picture, "PNG")
    picture.seek(0)
    source.add_picture(picture)
    output = io.BytesIO()
    source.save(output)
    response = client.post(
        "/api/materials",
        files={
            "file": (
                "lesson.docx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert response.status_code == 201, response.text
    material = response.json()
    assert material["status"] == "needs_review"
    assert material["report"]["blockCount"] == 3
    assert material["blocks"][1]["rows"][1][1] == "My name is Amy."
    image = material["blocks"][2]
    assert image["type"] == "image"
    assert client.get(f"/api/assets/{image['assetId']}").headers["content-type"] == "image/png"
    assert client.get(f"/api/materials/{material['id']}").json() == material
    assert (
        client.post("/api/materials", files={"file": ("broken.docx", b"invalid zip")}).status_code
        == 422
    )


def asset_job_fixture(environment, job_id="asset-job", kind="image", *, audio_mode="speech", audio_text="Hello! Hi!", video_content="A cat in a garden", video_soundscape=""):
    app, original_settings = environment
    settings = original_settings.model_copy(update={"asset_mcp_url": "http://assets.invalid/mcp"})
    data = {"kind": kind, "slotId": "slot_2", "objectId": "2", "sourceIndex": 0, "purpose": "用于课堂观察", "content": "A cat in a garden", "style": "children's illustration"}
    if kind == "audio":
        data.update(content="A classroom greeting", audioMode=audio_mode, lyrics=audio_text, targetDurationSeconds=20, style="Clear age-appropriate English audio")
    elif kind == "video":
        data.update(targetDurationSeconds=5, content=video_content, soundscape=video_soundscape)
    requirement = PlannedMedia(**data)
    blueprint = SimpleNamespace(pageId="p1", pendingMedia=[requirement], prototype=SimpleNamespace(slots=[SimpleNamespace(id="slot_2", media=None)]), regions={"slot_2": {"frameEmu": {"w": 1600, "h": 900}}})
    with app.state.sessions() as db:
        job = GenerationJob(id=job_id, idempotency_key=job_id, request_hash="a" * 64, request={"schemaVersion": "0.5.0"}, model="unused", endpoint="unused", status="awaiting_assets", stage="materials", plan={"mediaStyle": "gentle classroom style"})
        db.add(job)
        db.flush()
        asset_jobs.ensure_material_tasks(db, job, SimpleNamespace(pages=[blueprint]), settings)
        task_id = asset_jobs.material_rows(db, job_id)[0][1].id
        db.commit()
    return app, settings, task_id


def fake_asset_client(monkeypatch, *, submit_error=False, inline=True, include_content=False):
    output = io.BytesIO()
    Image.new("RGB", (8, 8), "green").save(output, "PNG")
    payload = output.getvalue()
    calls = []

    class Client:
        tools = {
            "generate_image": {"name": "generate_image", "inputSchema": {"type": "object", "properties": {"prompt": {"type": "string"}, "size": {"type": "string"}, "seed": {"type": "integer"}}, "required": ["prompt"]}},
            "generate_music": {"name": "generate_music", "inputSchema": {"type": "object", "properties": {"lyrics": {"type": "string", "minLength": 1}, "style": {"type": "string"}, "max_new_tokens": {"type": "integer"}, "seed": {"type": "integer"}}, "required": ["lyrics", "style"]}},
            "generate_video": {"name": "generate_video", "inputSchema": {"type": "object", "properties": {"description": {"type": "string"}, "duration": {"type": "integer"}, "aspect_ratio": {"type": "string", "enum": list(asset_jobs.VIDEO_ASPECT_RATIOS) + ["auto"]}, "short_edge": {"type": "integer"}, "soundscape": {"type": "string"}, "music": {"type": "string"}, "seed": {"type": "integer"}}, "required": ["description"]}},
            "get_job_status": {"name": "get_job_status", "inputSchema": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]}},
            "get_job_result": {"name": "get_job_result", "inputSchema": {"type": "object", "properties": {"job_id": {"type": "string"}, "include_content" if include_content else "inline": {"type": "boolean"}}, "required": ["job_id"]}},
        }
        validate_arguments = AssetMCP.validate_arguments

        def __init__(self, *args):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def call(self, name, arguments):
            self.validate_arguments(name, arguments)
            calls.append((name, dict(arguments)))
            if name.startswith("generate_"):
                if submit_error:
                    raise AppError(503, "asset_mcp_transport", "response lost")
                return {"job_id": "remote-job-1", "status": "queued"}
            if name == "get_job_status":
                return {"status": "completed", "created_at": 1000, "started_at": 1010, "finished_at": 1015, "queue_position": None}
            return {"path": "/remote/result.png", "size_bytes": len(payload) if inline else 60 * 1024 * 1024, "content_b64": base64.b64encode(payload).decode() if inline else None, "result_meta": {"format": "png", "seed": 42}}

    monkeypatch.setattr(asset_jobs, "AssetMCP", Client)
    return calls


def make_asset_due(app, task_id):
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        task.next_poll_at = now() - timedelta(seconds=1)
        db.commit()


def test_asset_submission_polling_retrieval_and_cross_job_reuse(environment, monkeypatch):
    app, settings, task_id = asset_job_fixture(environment)
    assert asset_job_fixture(environment, "second-job")[2] == task_id
    calls = fake_asset_client(monkeypatch)
    assert asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    make_asset_due(app, task_id)
    assert asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    make_asset_due(app, task_id)
    assert asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert [name for name, _ in calls] == ["generate_image", "get_job_status", "get_job_result"]
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        assert task.status == "succeeded" and task.asset_id
        assert task.timings["queueMs"] == 10000 and task.timings["generationMs"] == 5000
        assert task.timings["submitMs"] >= 0 and task.timings["fetchMs"] >= 0
        assert task.submitted_arguments == task.arguments
        view = asset_jobs.task_views(db, "asset-job")[0]
        assert view["artifact"]["sha256"] and "path" not in view["artifact"]
    assert asset_job_fixture(environment, "third-job")[2] == task_id
    assert not asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert len(calls) == 3


def test_lost_submission_response_never_automatically_resubmits(environment, monkeypatch):
    app, settings, task_id = asset_job_fixture(environment)
    calls = fake_asset_client(monkeypatch, submit_error=True)
    assert not asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert not asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        assert task.status == "submission_unknown" and task.attempt == 1
        with pytest.raises(AppError) as unknown:
            asset_jobs.resume_task(db, task, settings)
        assert unknown.value.code == "asset_submission_unknown"
    assert [name for name, _ in calls] == ["generate_image"]


def test_submission_checkpoint_restores_remote_job_after_process_loss(environment, monkeypatch):
    app, settings, task_id = asset_job_fixture(environment)
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        task.status, task.attempt = "submitting", 1
        task.lease_until = now() - timedelta(seconds=1)
        record = {"requestHash": task.request_hash, "remoteJobId": "already-submitted", "timings": {"submitMs": 10}}
        LocalStorage(settings.data_root).publish(asset_jobs._checkpoint_key(task), json.dumps(record).encode())
        db.commit()
    calls = fake_asset_client(monkeypatch)
    assert asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert calls == [("get_job_status", {"job_id": "already-submitted"})]
    with app.state.sessions() as db:
        assert db.get(AssetGenerationTask, task_id).remote_job_id == "already-submitted"


def test_large_path_only_result_blocks_fetch_without_new_generation(environment, monkeypatch):
    app, settings, task_id = asset_job_fixture(environment)
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        task.status, task.remote_job_id, task.attempt = "retrieving", "large-existing", 1
        task.progress = {"status": "completed"}
        db.commit()
    calls = fake_asset_client(monkeypatch, inline=False)
    assert asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        assert task.status == "fetch_blocked" and task.asset_id is None
        assert task.result["size_bytes"] == 60 * 1024 * 1024
        asset_jobs.resume_task(db, task, settings)
        assert task.status == "retrieving" and task.remote_job_id == "large-existing"
        db.commit()
    assert asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert all(name == "get_job_result" for name, _ in calls)


def test_audio_submission_cannot_replace_confirmed_text_with_configured_fallback(environment, monkeypatch):
    app, settings, task_id = asset_job_fixture(environment, kind="audio")
    settings = settings.model_copy(update={"asset_music_instrumental_lyrics": "[Instrumental]"})
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        task.arguments = {**task.arguments, "lyrics": "[Instrumental]"}
        db.commit()
    calls = fake_asset_client(monkeypatch)
    original_client = asset_jobs.AssetMCP

    class UnexpectedConnection(original_client):
        def __enter__(self):
            pytest.fail("Changed audio text must be blocked before connecting")

    monkeypatch.setattr(asset_jobs, "AssetMCP", UnexpectedConnection)
    assert not asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert calls == []
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        assert task.status == "blocked" and task.attempt == 0
        assert task.remote_job_id is None and task.submitted_arguments is None
        assert task.error["code"] == "asset_audio_plan_mismatch"
        assert asset_jobs.material_rows(db, "asset-job")[0][0].requirement["audioMode"] == "speech"


def test_speech_submission_uses_confirmed_text_without_instrumental_fallback(environment, monkeypatch):
    app, settings, task_id = asset_job_fixture(environment, kind="audio")
    settings = settings.model_copy(update={"asset_music_instrumental_lyrics": "[Instrumental]"})
    calls = fake_asset_client(monkeypatch)
    assert asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        assert task.submitted_arguments["lyrics"] == "Hello! Hi!"
        assert "instrumental, no vocals" not in task.submitted_arguments["style"]
    assert [name for name, _ in calls] == ["generate_music"]


@pytest.mark.parametrize("mode,text,style_hint", [("speech", "This is my family.", "教学课件中的自然口语示范"), ("dialogue", "[Girl] Who is she?\n[Boy] She is my sister.", "教学课件中的自然情境对白")])
def test_audio_submission_supports_spoken_modes_without_rewriting_text(environment, monkeypatch, mode, text, style_hint):
    app, settings, task_id = asset_job_fixture(environment, kind="audio", audio_mode=mode, audio_text=text)
    calls = fake_asset_client(monkeypatch)
    assert asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert [name for name, _ in calls] == ["generate_music"]
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        assert task.submitted_arguments["lyrics"] == text
        assert style_hint in task.submitted_arguments["style"]
        assert "gentle classroom style" not in task.submitted_arguments["style"]


@pytest.mark.parametrize("mode,text", [("music", "[Instrumental]"), ("song", "Hello! Hi!")])
def test_unsubmitted_legacy_music_and_songs_are_blocked_before_connecting(environment, monkeypatch, mode, text):
    app, settings, task_id = asset_job_fixture(environment, kind="audio", audio_mode=mode, audio_text=text)
    calls = fake_asset_client(monkeypatch)
    original_client = asset_jobs.AssetMCP

    class UnexpectedConnection(original_client):
        def __enter__(self):
            pytest.fail("Music and song requests must be blocked before connecting")

    monkeypatch.setattr(asset_jobs, "AssetMCP", UnexpectedConnection)
    assert not asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert calls == []
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        assert task.status == "blocked" and task.attempt == 0
        assert task.remote_job_id is None and task.submitted_arguments is None
        assert task.error["code"] == "asset_audio_plan_mismatch"
        assert asset_jobs.material_rows(db, "asset-job")[0][0].requirement["audioMode"] == mode


@pytest.mark.parametrize("mode,text", [("music", "[Instrumental]"), ("song", "Hello! Hi!")])
def test_already_submitted_legacy_audio_keeps_polling_original_remote_job(environment, monkeypatch, mode, text):
    app, settings, task_id = asset_job_fixture(environment, kind="audio", audio_mode=mode, audio_text=text)
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        task.status, task.remote_job_id, task.attempt = "queued", "existing-audio", 1
        task.submitted_arguments = dict(task.arguments)
        db.commit()
    calls = fake_asset_client(monkeypatch)
    assert asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert calls == [("get_job_status", {"job_id": "existing-audio"})]
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        assert task.status == "retrieving"
        assert task.remote_job_id == "existing-audio" and task.attempt == 1
        assert asset_jobs.material_rows(db, "asset-job")[0][0].requirement["audioMode"] == mode


def test_cancelled_courseware_does_not_submit_unstarted_materials(environment, monkeypatch):
    app, settings, task_id = asset_job_fixture(environment)
    with app.state.sessions() as db:
        db.get(GenerationJob, "asset-job").status = "cancelled"
        db.commit()
    calls = fake_asset_client(monkeypatch)
    assert not asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert calls == []


def test_cancellation_during_mcp_initialization_prevents_submission(environment, monkeypatch):
    app, settings, task_id = asset_job_fixture(environment)
    calls = fake_asset_client(monkeypatch)
    original_client = asset_jobs.AssetMCP

    class CancelDuringInitialization(original_client):
        def __enter__(self):
            with app.state.sessions() as db:
                db.get(GenerationJob, "asset-job").status = "cancelled"
                db.commit()
            return self

    monkeypatch.setattr(asset_jobs, "AssetMCP", CancelDuringInitialization)
    assert not asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert calls == []
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        assert task.status == "prepared" and task.attempt == 0
        assert task.lease_token is None and task.lease_until is None


@pytest.mark.parametrize("normalize", [False, True])
def test_video_preparation_reuses_real_poster_and_keeps_original_asset(environment, monkeypatch, normalize):
    from pathlib import Path
    from app.core.identifiers import digest
    from app.repositories.models import Asset
    from app.services.materials import native_media

    app, settings = environment
    payload = b"source video fixture"
    sha = digest(payload)
    source_key = f"data/generated-assets/{sha}/source.mp4"
    LocalStorage(settings.data_root).publish(source_key, payload)
    calls = []

    def process(arguments, configured):
        calls.append(arguments)
        if arguments[0] == configured.native_ffprobe:
            converted = "compatible" in Path(arguments[-1]).name
            codec = "hevc" if normalize and not converted else "h264"
            return json.dumps({"format": {"duration": "5", "format_name": "mov,mp4"}, "streams": [{"codec_type": "video", "codec_name": codec, "width": 1280, "height": 720, "pix_fmt": "yuv420p"}]}).encode()
        if arguments[-1].endswith(".png"):
            Image.new("RGB", (32, 18), "blue").save(arguments[-1], "PNG")
        elif arguments[-1].endswith(".mp4"):
            Path(arguments[-1]).write_bytes(b"compatible video fixture")
        return b""

    monkeypatch.setattr(native_media, "_execute", process)
    requirement = PlannedMedia(kind="video", slotId="slot_2", objectId="2", sourceIndex=0, purpose="观察场景", content="A garden", style="soft illustration", targetDurationSeconds=5)
    slot = SimpleNamespace(id="slot_2", kind="video", media=SimpleNamespace(playback=[]))
    with app.state.sessions() as db:
        asset = Asset(id="source-video", sha256=sha, storage_key=source_key, media_type="video/mp4")
        db.add(asset)
        db.flush()
        prepared = native_media.prepare_native_media(requirement, slot, asset, db, settings)
        first_count = len(calls)
        repeated = native_media.prepare_native_media(requirement, slot, asset, db, settings)
        assert repeated == prepared and len(calls) == first_count
        assert prepared.durationSeconds == 5 and prepared.poster is not None
        assert native_media.media_bytes(prepared.poster, db, settings).startswith(b"\x89PNG")
        assert prepared.asset.id != asset.id if normalize else prepared.asset.id == asset.id
        assert (prepared.sourceAsset.id if prepared.sourceAsset else asset.id) == asset.id
    assert LocalStorage(settings.data_root).path(source_key).read_bytes() == payload


@pytest.mark.parametrize("failure,expected_code,expected_type", [
    ("connect", "asset_mcp_transport", "ConnectError"),
    ("timeout", "asset_mcp_transport", "ConnectTimeout"),
    ("disconnect", "asset_mcp_transport", "RemoteProtocolError"),
    ("http", "asset_mcp_http", "HTTPStatusError"),
    ("html", "asset_mcp_decode", "JSONDecodeError"),
])
def test_mcp_failure_records_phase_and_underlying_category_without_response_payload(environment, failure, expected_code, expected_type):
    _, settings = environment

    def respond(request):
        if failure == "connect":
            try:
                raise OSError(113, "No route to host")
            except OSError as cause:
                raise httpx.ConnectError("Unavailable", request=request) from cause
        if failure == "timeout":
            raise httpx.ConnectTimeout("Timed out", request=request)
        if failure == "disconnect":
            raise httpx.RemoteProtocolError("Connection closed", request=request)
        return httpx.Response(403 if failure == "http" else 200, text="private-response-body")

    client = AssetMCP(settings, "http://assets.invalid/mcp")
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(respond))
    try:
        with pytest.raises(AppError) as caught:
            client.rpc("initialize", {})
    finally:
        client.client.close()
    error = caught.value
    assert error.code == expected_code
    assert error.details["method"] == "initialize"
    assert error.details["errorType"] == expected_type
    assert error.details["elapsedMs"] >= 0
    assert "private-response-body" not in json.dumps(error.details)
    if failure == "connect":
        assert error.details["errno"] == 113
    if failure == "http":
        assert error.details["httpStatus"] == 403


def test_mcp_initialization_diagnostics_are_persisted_without_submitting_assets(environment, monkeypatch):
    app, settings, task_id = asset_job_fixture(environment)

    class UnavailableClient:
        def __init__(self, *args):
            pass

        def __enter__(self):
            raise AppError(503, "asset_mcp_transport", "素材服务无法建立连接（MCP 初始化）", method="initialize", errorType="ConnectError", errno=113, elapsedMs=21000)

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(asset_jobs, "AssetMCP", UnavailableClient)
    assert not asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        assert task.attempt == 0 and task.remote_job_id is None
        assert task.error["details"] == {"method": "initialize", "errorType": "ConnectError", "errno": 113, "elapsedMs": 21000}
        assert task.timings == {}


def test_cancelled_partial_planning_resumes_checkpoints_in_new_job(client, environment, monkeypatch):
    from app.core.identifiers import fingerprint
    from app.schemas.generation import GenerationRequest

    app, _ = environment
    request = GenerationRequest(prompt="Continue a garden lesson", templateId="pinned", pageCount=4, idempotencyKey="partial-source")
    checkpoint = {"schemaVersion": "native-outline/4", "layoutPolicy": "native-region-layout/1", "allocationPolicy": "shared-region-budget/1", "templateFingerprint": "b" * 64, "drafts": {"p1": {"pageId": "p1", "title": "Garden"}}, "pages": {}, "layoutValidation": {}, "imageRetrieval": {}, "failures": [], "repairCounts": {}}
    with app.state.sessions() as db:
        db.add(GenerationJob(id="partial-source", idempotency_key="partial-source", request_hash=fingerprint(request.model_dump()), request=request.model_dump(mode="json"), model="fixture", endpoint="unused", status="cancelled", stage="teaching-planning", native_planning=checkpoint, template_input={"packageFingerprint": "b" * 64}, report={"cancelledFrom": {"status": "running", "outlineConfirmed": False}}))
        db.commit()
    monkeypatch.setattr("app.services.generation.workflow.load_snapshot", lambda *args: (b"pinned source", None, {}))
    monkeypatch.setattr("app.services.generation.workflow.require_model", lambda *args: None)
    result = client.post("/api/generations/partial-source/resume", json={"idempotencyKey": "continue-partial"})
    assert result.status_code == 202 and result.json()["status"] == "queued"
    assert result.json()["stage"] == "planning" and result.json()["plan"] is None
    with app.state.sessions() as db:
        continued = db.get(GenerationJob, result.json()["id"])
        original = db.get(GenerationJob, "partial-source")
        assert continued.id != original.id and original.status == "cancelled"
        assert continued.native_planning["drafts"] == original.native_planning["drafts"]
        assert continued.template_input == original.template_input
        assert continued.attempt == 0 and original.report["resumedAs"] == continued.id


def test_cancelled_resume_obeys_existing_active_generation_quota(client, environment):
    app, _, _ = asset_job_fixture(environment, "active-one")
    asset_job_fixture(environment, "active-two")
    with app.state.sessions() as db:
        db.add(GenerationJob(id="quota-cancelled", idempotency_key="quota-cancelled", request_hash="c" * 64, request={"schemaVersion": "0.5.0"}, model="fixture", endpoint="unused", status="cancelled", stage="planning"))
        db.commit()
    result = client.post("/api/generations/quota-cancelled/resume", json={"idempotencyKey": "quota-resume"})
    assert result.status_code == 429
    with app.state.sessions() as db:
        assert db.get(GenerationJob, "quota-cancelled").status == "cancelled"
        assert not (db.get(GenerationJob, "quota-cancelled").report or {}).get("resumedAs")


def stored_asset_preflight(db, job_id):
    link = db.get(GenerationMaterial, (job_id, "p1", "slot_2"))
    return SimpleNamespace(pages=[SimpleNamespace(pageId=link.page_id, pendingMedia=[PlannedMedia.model_validate(link.requirement)])])


def test_unsubmitted_legacy_video_is_rebound_once_without_overwriting_original(environment):
    app, settings, previous_id = asset_job_fixture(environment, kind="video")
    with app.state.sessions() as db:
        previous = db.get(AssetGenerationTask, previous_id)
        previous.arguments = {**previous.arguments, "aspect_ratio": "140:79"}
        previous.request_hash = fingerprint({"version": "asset-request/1", "tool": previous.tool_name, "arguments": previous.arguments})
        previous.status = "blocked"
        previous.error = {"code": "asset_mcp_contract", "message": "old aspect ratio"}
        db.commit()
        job = db.get(GenerationJob, "asset-job")
        asset_jobs.ensure_material_tasks(db, job, stored_asset_preflight(db, job.id), settings)
        db.commit()
        replacement = asset_jobs.material_rows(db, job.id)[0][1]
        assert replacement.id != previous_id and replacement.arguments["aspect_ratio"] == "16:9"
        assert replacement.request_hash != previous.request_hash
        assert previous.arguments["aspect_ratio"] == "140:79" and previous.error["message"] == "old aspect ratio"
        assert previous.attempt == 0 and previous.remote_job_id is None
        asset_jobs.ensure_material_tasks(db, job, stored_asset_preflight(db, job.id), settings)
        db.commit()
        assert asset_jobs.material_rows(db, job.id)[0][1].id == replacement.id


@pytest.mark.parametrize("status,attempt,remote_id,busy", [
    ("queued", 1, "existing-video", False),
    ("submission_unknown", 1, None, False),
    ("prepared", 0, None, True),
])
def test_video_ratio_repair_preserves_submitted_uncertain_and_leased_tasks(environment, status, attempt, remote_id, busy):
    app, settings, task_id = asset_job_fixture(environment, kind="video")
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        task.arguments = {**task.arguments, "aspect_ratio": "140:79"}
        task.status, task.attempt, task.remote_job_id = status, attempt, remote_id
        if busy:
            task.lease_token, task.lease_until = "active-video-lease", now() + timedelta(minutes=2)
        job = db.get(GenerationJob, "asset-job")
        asset_jobs.ensure_material_tasks(db, job, stored_asset_preflight(db, job.id), settings)
        db.commit()
        assert asset_jobs.material_rows(db, job.id)[0][1].id == task_id
        assert task.arguments["aspect_ratio"] == "140:79" and task.remote_job_id == remote_id


@pytest.mark.parametrize("script,soundscape", [
    ('0-2 seconds: Girl points at Grandma and says in English: "This is my grandma." 2-5 seconds: Boy points at Dad and says in English: "This is my father."', "Girl and boy use distinct clear English voices at a slow classroom pace, with quiet room ambience."),
    ('0-5 seconds: A girl points at a family tree. A caption reads "My family". No spoken dialogue or narration.', "Quiet room ambience and paper rustling only. No human voices."),
])
def test_video_submission_preserves_script_and_soundscape_with_explicit_speech_rules(environment, monkeypatch, script, soundscape):
    app, settings, task_id = asset_job_fixture(environment, kind="video", video_content=script, video_soundscape=soundscape)
    calls = fake_asset_client(monkeypatch)

    assert asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert [name for name, _ in calls] == ["generate_video"]
    submitted = calls[0][1]
    assert submitted["description"].startswith(script + "\n")
    assert "Teaching purpose: 用于课堂观察" in submitted["description"]
    assert "Each named speaker must say their assigned lines exactly" in submitted["description"]
    assert "If no spoken lines are explicitly scripted, generate no speech or vocalizations" in submitted["description"]
    assert "Do not read speaker labels, timestamps or stage directions" in submitted["description"]
    assert submitted["soundscape"] == soundscape
    assert submitted["duration"] == 5
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        assert task.submitted_arguments == submitted
        link = asset_jobs.material_rows(db, "asset-job")[0][0]
        assert link.requirement["content"] == script
        assert link.requirement["soundscape"] == soundscape


def test_stale_video_queue_message_submits_supported_ratio_and_records_actual_arguments(environment, monkeypatch):
    app, settings, task_id = asset_job_fixture(environment, kind="video")
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        task.arguments = {**task.arguments, "aspect_ratio": "140:79"}
        db.commit()
    calls = fake_asset_client(monkeypatch)
    assert asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert [name for name, _ in calls] == ["generate_video"]
    assert calls[0][1]["aspect_ratio"] == "16:9"
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        assert task.arguments["aspect_ratio"] == "140:79"
        assert task.submitted_arguments["aspect_ratio"] == "16:9" and task.remote_job_id
    assert not asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert len(calls) == 1


def test_endpoint_change_relinks_only_unsubmitted_request_and_keeps_original_record(environment):
    app, settings, previous_id = asset_job_fixture(environment)
    settings = settings.model_copy(update={"asset_mcp_url": "http://new-assets.invalid/mcp"})
    with app.state.sessions() as db:
        previous = db.get(AssetGenerationTask, previous_id)
        previous.error, previous.failures = {"code": "asset_mcp_transport", "message": "old endpoint unavailable"}, 1
        job = db.get(GenerationJob, "asset-job")
        asset_jobs.ensure_material_tasks(db, job, stored_asset_preflight(db, job.id), settings)
        db.commit()
        task = asset_jobs.material_rows(db, job.id)[0][1]
        assert task.id != previous_id and task.service_url == settings.asset_mcp_url
        assert task.arguments == previous.arguments and task.request_hash == previous.request_hash
        assert previous.failures == 1 and previous.error["message"] == "old endpoint unavailable"
        task_id = task.id
        asset_jobs.ensure_material_tasks(db, job, stored_asset_preflight(db, job.id), settings)
        db.commit()
        assert asset_jobs.material_rows(db, job.id)[0][1].id == task_id


@pytest.mark.parametrize("status,attempt,remote_id,busy", [
    ("queued", 1, "remote-existing", False),
    ("submission_unknown", 1, None, False),
    ("prepared", 0, None, True),
])
def test_endpoint_change_does_not_move_submitted_uncertain_or_leased_task(environment, status, attempt, remote_id, busy):
    app, settings, task_id = asset_job_fixture(environment)
    settings = settings.model_copy(update={"asset_mcp_url": "http://new-assets.invalid/mcp"})
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        task.status, task.attempt, task.remote_job_id = status, attempt, remote_id
        if busy:
            task.lease_token, task.lease_until = "active-lease", now() + timedelta(minutes=2)
        job = db.get(GenerationJob, "asset-job")
        asset_jobs.ensure_material_tasks(db, job, stored_asset_preflight(db, job.id), settings)
        db.commit()
        assert asset_jobs.material_rows(db, job.id)[0][1].id == task_id
        assert task.service_url == "http://assets.invalid/mcp" and task.remote_job_id == remote_id


def test_get_result_uses_include_content_from_actual_tool_schema(environment, monkeypatch):
    app, settings, task_id = asset_job_fixture(environment)
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        task.status, task.remote_job_id, task.attempt = "retrieving", "new-service-job", 1
        db.commit()
    calls = fake_asset_client(monkeypatch, include_content=True)
    assert asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert calls == [("get_job_result", {"job_id": "new-service-job", "include_content": True})]
    with app.state.sessions() as db:
        assert db.get(AssetGenerationTask, task_id).status == "succeeded"


def test_old_endpoint_queue_message_cannot_submit_after_configuration_changes(environment, monkeypatch):
    app, settings, task_id = asset_job_fixture(environment)
    calls = fake_asset_client(monkeypatch)
    settings = settings.model_copy(update={"asset_mcp_url": "http://new-assets.invalid/mcp"})
    assert not asset_jobs.run_asset_task(task_id, settings, app.state.sessions)
    assert calls == []
    with app.state.sessions() as db:
        task = db.get(AssetGenerationTask, task_id)
        assert task.attempt == 0 and task.remote_job_id is None


