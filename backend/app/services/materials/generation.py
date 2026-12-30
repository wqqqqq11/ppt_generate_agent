"""Durable asset submissions, polling and retrieval, independent of deck leases."""

import base64
import binascii
import copy
import io
import json
import logging
import math
import re
import wave
from datetime import timedelta
from fractions import Fraction
from time import perf_counter

from PIL import Image
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.errors import AppError
from app.core.identifiers import digest, fingerprint, new_id
from app.core.storage import LocalStorage
from app.core.time import now
from app.repositories.models import Asset, AssetGenerationTask, GenerationJob, GenerationMaterial
from app.schemas.generation import GeneratedMediaPlan
from app.services.materials.mcp import AssetMCP

logger = logging.getLogger("ppt_agent.assets")
POLLABLE = {"prepared", "queued", "processing", "retrieving"}
RETRYABLE = {"blocked", "read_failed", "fetch_blocked"}
VIDEO_ASPECT_RATIOS = ("21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
VIDEO_SPEECH_RULES = (
    "Generate speech only for lines explicitly scripted as spoken dialogue or narration. "
    "Each named speaker must say their assigned lines exactly, in the specified language, order and shot timing. "
    "Use clear pronunciation and an age-appropriate pace, with distinct, consistent voices for different speakers. "
    "Synchronize speech with the speaking character's mouth movement and actions. "
    "Do not read speaker labels, timestamps or stage directions. "
    "Captions and speech bubbles are visual text, not instructions to speak, unless explicitly scripted as spoken lines. "
    "Do not replace required speech with captions, gestures, sound effects or background music. "
    "Do not invent, translate, paraphrase, omit or add dialogue, or generate gibberish or indistinct vocalizations. "
    "If no spoken lines are explicitly scripted, generate no speech or vocalizations; use only the specified environmental sounds."
)


def nearest_video_aspect_ratio(ratio):
    """Map native geometry to the backend's enumerated t2va aspect ratios."""
    try:
        value = ratio if isinstance(ratio, Fraction) else Fraction(ratio.replace(":", "/"))
        if value <= 0:
            raise ValueError("non-positive video aspect ratio")
        return min(VIDEO_ASPECT_RATIOS, key=lambda candidate: abs(math.log(float(value / Fraction(candidate.replace(":", "/"))))))
    except (AttributeError, TypeError, ValueError, ZeroDivisionError, OverflowError) as error:
        raise AppError(422, "asset_video_aspect_ratio", "视频区域宽高比无效，无法选择服务支持的画幅") from error


def _request_seed(tool, arguments):
    frozen = {key: value for key, value in arguments.items() if key != "seed"}
    return int(fingerprint({"tool": tool, "arguments": frozen})[:8], 16) % (2**31)


def _video_arguments(arguments):
    adapted = dict(arguments)
    ratio = adapted.get("aspect_ratio")
    if ratio is not None and ratio != "auto" and ratio not in VIDEO_ASPECT_RATIOS:
        adapted["aspect_ratio"] = nearest_video_aspect_ratio(ratio)
        adapted["seed"] = _request_seed("generate_video", adapted)
    return adapted


def request_for(requirement, blueprint, settings, lesson_style=""):
    slot = next(slot for slot in blueprint.prototype.slots if slot.id == requirement.slotId)
    frame = next((region.get("frameEmu") or region.get("imageFrameEmu") for key, region in blueprint.regions.items() if key == slot.id), None)
    if frame is None and slot.media is not None:
        frame = slot.media.frame
    ratio = Fraction(frame["w"], frame["h"]).limit_denominator(1000) if frame and frame["h"] > 0 else Fraction(16, 9)
    style = "\n".join(part for part in (lesson_style, requirement.style) if part)
    if requirement.kind == "image":
        width = math.ceil(math.sqrt(2048 * 2048 * float(ratio)) / 64) * 64
        height = math.ceil(math.sqrt(2048 * 2048 / float(ratio)) / 64) * 64
        if max(width, height) > 16384:
            raise AppError(422, "asset_image_shape", "图片区域比例过于极端，请调整模板区域")
        tool = "generate_image"
        arguments = {"prompt": f"{requirement.content}\nStyle: {style}\nComposition: {requirement.composition}\nTeaching purpose: {requirement.purpose}", "size": f"{width}x{height}"}
    elif requirement.kind == "video":
        tool = "generate_video"
        description = (
            f"{requirement.content}\nStyle: {style}\nComposition: {requirement.composition}"
            f"\nTeaching purpose: {requirement.purpose}\nSpeech and dialogue rules: {VIDEO_SPEECH_RULES}"
        )
        arguments = {"description": description, "duration": requirement.targetDurationSeconds, "aspect_ratio": nearest_video_aspect_ratio(ratio), "short_edge": 768, "soundscape": requirement.soundscape, "music": requirement.music or "N/A"}
    else:
        tool = "generate_music"
        # Audio has its own voice/performance style; visual palette instructions
        # from the lesson must not turn spoken teaching into a song.
        style = requirement.style
        if requirement.audioMode == "speech":
            style = (
                "教学课件中的自然口语示范，按给定文本准确朗读，像教师示范一句话供学生听清，而不是音乐表演。"
                "语速舒缓但连续，按语义短暂停顿，不逐字拖长、不拉长元音、不按固定拍子顿读，不为凑时长添加重复或长空白。"
                f"\n本页声音要求：{requirement.style}"
                "\n按自然朗读执行，不演唱、不说唱、不吟诵，不将节奏或拍手要求转成半说半唱；"
                "只读给定原文，不自行加入串场口令、解释或额外内容。录音清晰干净，无伴奏、无哼唱、无人声铺底。"
            )
        elif requirement.audioMode == "dialogue":
            style = (
                "教学课件中的自然情境对白，按角色标记依次说出各自的准确台词，角色声音自然、稳定且可区分，角色标记不读出声。"
                "发音清晰，语速舒缓而连贯，轮次间自然停顿，不逐字拖长、不按拍子说话，不用夸张表演腔。"
                f"\n本页声音要求：{requirement.style}"
                "\n按自然对话执行，不演唱、不说唱、不吟诵，不半说半唱；不增加教师旁白、串场口令或脚本外台词。"
                "录音清晰干净，无伴奏、无哼唱、无人声铺底，不为凑时长拖音或重复。"
            )
        arguments = {"lyrics": requirement.lyrics, "style": style, "max_new_tokens": 25 * requirement.targetDurationSeconds}
    # One frozen request has one seed across restarts and consumers.
    arguments["seed"] = _request_seed(tool, arguments)
    return tool, arguments


def _task_for_request(db, endpoint, request_hash, kind, tool, arguments):
    task = db.scalar(select(AssetGenerationTask).where(AssetGenerationTask.service_url == endpoint, AssetGenerationTask.request_hash == request_hash))
    if task is None:
        try:
            with db.begin_nested():
                task = AssetGenerationTask(id=new_id(), service_url=endpoint, request_hash=request_hash, kind=kind, tool_name=tool, arguments=copy.deepcopy(arguments), status="prepared", progress={}, timings={})
                db.add(task)
                db.flush()
        except IntegrityError:
            task = db.scalar(select(AssetGenerationTask).where(AssetGenerationTask.service_url == endpoint, AssetGenerationTask.request_hash == request_hash))
            if task is None:
                raise
    return task


def ensure_material_tasks(db, job, preflight, settings):
    if not settings.asset_mcp_url:
        return False
    # The submit decision locks consumers before the asset task. Follow that
    # order when adapting a never-submitted request or its service endpoint.
    db.scalar(select(GenerationJob.id).where(GenerationJob.id == job.id).with_for_update())
    for blueprint in preflight.pages:
        for requirement in blueprint.pendingMedia:
            key = (job.id, blueprint.pageId, requirement.slotId)
            requirement_data = requirement.model_dump(mode="json")
            existing = db.get(GenerationMaterial, key)
            if existing is not None:
                if existing.requirement != requirement_data:
                    raise AppError(409, "asset_requirement_changed", "已确认素材需求发生变化，不能复用原任务", pageId=blueprint.pageId, slotId=requirement.slotId)
                previous = db.get(AssetGenerationTask, existing.task_id)
                if previous is None:
                    raise AppError(409, "asset_task_missing", "已确认的素材任务记录缺失，需求仍保留")
                never_submitted = previous.status in {"prepared", "blocked", "read_failed"} and previous.attempt == 0 and not previous.remote_job_id and previous.submitted_arguments is None and previous.asset_id is None
                needs_ratio = never_submitted and previous.kind == "video" and _video_arguments(previous.arguments) != previous.arguments
                if previous.service_url == settings.asset_mcp_url and not needs_ratio:
                    continue
                previous = db.scalar(select(AssetGenerationTask).where(AssetGenerationTask.id == existing.task_id).with_for_update().execution_options(populate_existing=True))
                if previous is None:
                    raise AppError(409, "asset_task_missing", "已确认的素材任务记录缺失，需求仍保留")
                untouched = previous.status in {"prepared", "blocked", "read_failed"} and previous.attempt == 0 and not previous.remote_job_id and previous.submitted_arguments is None and previous.asset_id is None and (previous.lease_until is None or previous.lease_until <= now())
                if not untouched:
                    continue
                arguments = _video_arguments(previous.arguments) if previous.kind == "video" else previous.arguments
                if previous.service_url != settings.asset_mcp_url or arguments != previous.arguments:
                    request_hash = fingerprint({"version": "asset-request/1", "tool": previous.tool_name, "arguments": arguments}) if arguments != previous.arguments else previous.request_hash
                    task = _task_for_request(db, settings.asset_mcp_url, request_hash, previous.kind, previous.tool_name, arguments)
                    existing.task_id = task.id
                    logger.info("asset_request_rebound job_id=%s previous_task_id=%s task_id=%s endpoint_changed=%s parameters_changed=%s", job.id, previous.id, task.id, previous.service_url != settings.asset_mcp_url, arguments != previous.arguments)
                continue
            tool, arguments = request_for(requirement, blueprint, settings, job.plan.get("mediaStyle", ""))
            request_hash = fingerprint({"version": "asset-request/1", "tool": tool, "arguments": arguments})
            task = _task_for_request(db, settings.asset_mcp_url, request_hash, requirement.kind, tool, arguments)
            db.add(GenerationMaterial(job_id=job.id, page_id=blueprint.pageId, slot_id=requirement.slotId, task_id=task.id, requirement=requirement_data))
    db.flush()
    return True


def _elapsed(start, end):
    if isinstance(start, (int, float)) and not isinstance(start, bool) and isinstance(end, (int, float)) and not isinstance(end, bool) and math.isfinite(start) and math.isfinite(end) and end >= start:
        return round((end - start) * 1000)
    return None


def _remote_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value):
        raise AppError(502, "asset_job_id", "素材服务没有返回有效任务 ID")
    return value


def _lease_update(db, task, token, **values):
    if values.get("lease_token", "unchanged") is None:
        values.setdefault("dispatched_at", None)
    changed = db.execute(update(AssetGenerationTask).where(AssetGenerationTask.id == task.id, AssetGenerationTask.lease_token == token).values(**values, updated_at=now()))
    db.commit()
    if changed.rowcount != 1:
        raise AppError(409, "asset_lease_lost", "素材任务执行权已被其他进程接管")


def _checkpoint_key(task):
    return f"data/asset-tasks/{task.id}/attempt-{task.attempt}/submission.json"


def _restore_submission(task, settings):
    path = LocalStorage(settings.data_root).path(_checkpoint_key(task))
    if not path.is_file():
        return None
    record = json.loads(path.read_bytes())
    if not isinstance(record, dict) or record.get("requestHash") != task.request_hash:
        raise AppError(409, "asset_submission_changed", "素材提交检查点与原请求不一致")
    _remote_id(record.get("remoteJobId"))
    if not isinstance(record.get("timings"), dict):
        raise AppError(409, "asset_submission_changed", "素材提交检查点缺少有效耗时记录")
    return record


def _import_inline(task, result, settings):
    metadata = {key: value for key, value in result.items() if key != "content_b64"}
    encoded = result.get("content_b64")
    if not isinstance(encoded, str) or not encoded:
        return None, metadata
    try:
        payload = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as error:
        raise AppError(502, "asset_result_invalid", "素材服务返回的文件编码无效") from error
    size = result.get("size_bytes")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0 or len(payload) != size:
        raise AppError(502, "asset_result_size", "取回的素材字节数与服务记录不一致")
    sha = digest(payload)
    if task.kind == "image":
        try:
            with Image.open(io.BytesIO(payload)) as image:
                format_name, dimensions = image.format, image.size
                image.verify()
            mime, extension = {"PNG": ("image/png", "png"), "JPEG": ("image/jpeg", "jpg"), "WEBP": ("image/webp", "webp")}[format_name]
        except (OSError, ValueError, KeyError, Image.DecompressionBombError) as error:
            raise AppError(502, "asset_image_invalid", "生成图片无法读取或格式不支持") from error
        metadata.update(width=dimensions[0], height=dimensions[1])
    elif task.kind == "audio" and payload[:4] == b"RIFF" and payload[8:12] == b"WAVE":
        try:
            with wave.open(io.BytesIO(payload)) as sound:
                metadata["durationSeconds"] = sound.getnframes() / sound.getframerate()
                if len(sound.readframes(sound.getnframes())) != sound.getnframes() * sound.getnchannels() * sound.getsampwidth():
                    raise wave.Error("Truncated PCM data")
        except (wave.Error, EOFError, ZeroDivisionError) as error:
            raise AppError(502, "asset_audio_invalid", "生成音频不是完整的 WAV 文件") from error
        mime, extension = "audio/wav", "wav"
    elif task.kind == "video" and len(payload) >= 16 and payload[4:8] == b"ftyp":
        mime, extension = "video/mp4", "mp4"
    else:
        raise AppError(502, "asset_format", "生成素材格式与音视频接入协议不一致")
    expected = (result.get("result_meta") or {}).get("sha256")
    if expected and expected != sha:
        raise AppError(502, "asset_result_hash", "素材文件指纹与服务记录不一致")
    key = f"data/generated-assets/{sha}/source.{extension}"
    LocalStorage(settings.data_root).publish(key, payload)
    metadata.update(sha256=sha, mediaType=mime, sizeBytes=size)
    return {"id": "generated-" + sha[:30], "storage_key": key, "sha256": sha, "media_type": mime}, metadata


def run_asset_task(task_id, settings, sessions):
    token = new_id()
    requirements = []
    with sessions() as db:
        task = db.scalar(select(AssetGenerationTask).where(AssetGenerationTask.id == task_id).with_for_update())
        if task is None or task.status not in POLLABLE | {"submitting"} or task.next_poll_at > now() or task.lease_until and task.lease_until > now():
            return False
        if task.status == "submitting":
            try:
                restored = _restore_submission(task, settings)
            except (AppError, OSError, ValueError, KeyError):
                logger.exception("asset_submission_checkpoint_failed task_id=%s", task.id)
                restored = None
            if restored:
                task.remote_job_id = _remote_id(restored["remoteJobId"])
                task.status, task.timings = "queued", restored["timings"]
            else:
                task.status = "submission_unknown"
                task.error = {"code": "asset_submission_unknown", "message": "提交进程中断且未获得可靠任务 ID；请在素材服务确认原任务，不能自动重复提交"}
                task.lease_until, task.lease_token = None, None
                db.commit()
                return False
        if task.status == "prepared":
            if task.attempt == 0 and task.service_url != settings.asset_mcp_url:
                # The coordinator will rebind eligible requests to the current
                # endpoint. A stale queue message must not contact the old one.
                return False
            requirements = db.scalars(select(GenerationMaterial.requirement).join(GenerationJob, GenerationJob.id == GenerationMaterial.job_id).where(GenerationMaterial.task_id == task.id, GenerationJob.status == "awaiting_assets")).all()
            if not requirements:
                return False
        task.lease_token, task.lease_until = token, now() + timedelta(seconds=settings.asset_task_lease_seconds)
        db.commit()
        db.expunge(task)
    sending = False
    try:
        arguments = dict(task.submitted_arguments or task.arguments)
        if task.status == "prepared" and task.kind == "audio":
            lyrics = arguments.get("lyrics")
            try:
                if not isinstance(lyrics, str):
                    raise ValueError("audio text must be a string")
                for item in requirements:
                    planned = GeneratedMediaPlan.model_validate(item)
                    if planned.kind != "audio" or planned.lyrics != lyrics:
                        raise ValueError("audio text differs from the confirmed plan")
            except ValueError as error:
                raise AppError(409, "asset_audio_plan_mismatch", "新音频仅允许朗读或对白，且文本必须与已确认需求一致；请重新规划不符合要求的音频，原需求和任务记录已保留") from error
        if task.status == "prepared" and task.kind == "video":
            # Also cover a stale queued message or an explicitly retried old
            # attempt. The original request remains frozen; actual submitted
            # parameters are checkpointed before the non-repeatable call.
            arguments = _video_arguments(arguments)
        with AssetMCP(settings, task.service_url) as client:
            if task.status == "prepared":
                submit_started = None

                def record_submission(tool):
                    nonlocal sending, submit_started
                    task.attempt += 1
                    task.timings = {**task.timings, "submitStartedAt": now().isoformat()}
                    with sessions() as db:
                        # Serialize cancellation against the final submission decision.
                        consumers = db.scalars(select(GenerationJob).join(GenerationMaterial, GenerationMaterial.job_id == GenerationJob.id).where(GenerationMaterial.task_id == task.id, GenerationJob.status == "awaiting_assets").order_by(GenerationJob.id).with_for_update(of=GenerationJob)).all()
                        if not consumers:
                            _lease_update(db, task, token, lease_token=None, lease_until=None)
                            return False
                        # Commit intent before the only non-repeatable RPC.
                        _lease_update(db, task, token, status="submitting", attempt=task.attempt, tool_schema=tool, submitted_arguments=arguments, timings=task.timings)
                    sending = True
                    submit_started = perf_counter()

                result = client.call(task.tool_name, arguments, before_send=record_submission)
                if result is None:
                    return False
                remote_id = _remote_id(result.get("job_id"))
                task.remote_job_id = remote_id
                timings = {**task.timings, "submitFinishedAt": now().isoformat(), "submitMs": round((perf_counter() - submit_started) * 1000)}
                task.timings = timings
                checkpoint = {"requestHash": task.request_hash, "remoteJobId": remote_id, "timings": timings}
                LocalStorage(settings.data_root).publish(_checkpoint_key(task), json.dumps(checkpoint, sort_keys=True).encode())
                with sessions() as db:
                    _lease_update(db, task, token, remote_job_id=remote_id, status="queued", progress={**task.progress, "status": "queued", "stage": "", "queue_position": None}, timings=timings, failures=0, error=None, lease_token=None, lease_until=None, next_poll_at=now() + timedelta(seconds=settings.asset_poll_seconds))
                logger.info("asset_submitted task_id=%s remote_job_id=%s duration_ms=%s", task.id, remote_id, timings["submitMs"])
                return True
            sending = False
            if task.status != "retrieving":
                result = client.call("get_job_status", {"job_id": task.remote_job_id})
                status = result.get("status")
                if status not in {"queued", "processing", "completed", "failed"}:
                    raise AppError(502, "asset_status", "素材服务返回了未知任务状态")
                timings = {**task.timings, "queueMs": _elapsed(result.get("created_at"), result.get("started_at")), "generationMs": _elapsed(result.get("started_at"), result.get("finished_at")), "remoteCreatedAt": result.get("created_at"), "remoteStartedAt": result.get("started_at"), "remoteFinishedAt": result.get("finished_at")}
                with sessions() as db:
                    _lease_update(db, task, token, status="retrieving" if status == "completed" else status, progress={**task.progress, **result}, timings=timings, error={"code": "asset_remote_failed", "message": str(result.get("error") or "素材生成失败")} if status == "failed" else None, failures=0, lease_token=None, lease_until=None, next_poll_at=now() + timedelta(seconds=settings.asset_poll_seconds))
                logger.info("asset_polled task_id=%s remote_job_id=%s status=%s", task.id, task.remote_job_id, status)
                return True
            retrieval_started = perf_counter()
            arguments = {"job_id": task.remote_job_id}
            properties = client.tools.get("get_job_result", {}).get("inputSchema", {}).get("properties", {})
            content_parameter = "include_content" if "include_content" in properties else "inline" if "inline" in properties else None
            if content_parameter:
                definition = properties[content_parameter]
                boolean = any(candidate.get("type") == "boolean" or isinstance(candidate.get("type"), list) and "boolean" in candidate["type"] for candidate in definition.get("anyOf", [definition]))
                arguments[content_parameter] = True if boolean else 1
            result = client.call("get_job_result", arguments)
            asset_data, metadata = _import_inline(task, result, settings)
            timings = {**task.timings, "fetchMs": round((perf_counter() - retrieval_started) * 1000), "fetchFinishedAt": now().isoformat()}
            with sessions() as db:
                if asset_data is None:
                    _lease_update(db, task, token, status="fetch_blocked", result=metadata, timings=timings, error={"code": "asset_no_inline_result", "message": "服务只返回服务器路径，没有可用的内联文件或已确认下载接口；原任务 ID 已保留，重试只会重新取回结果"}, lease_token=None, lease_until=None)
                else:
                    current = db.scalar(select(AssetGenerationTask).where(AssetGenerationTask.id == task.id).with_for_update())
                    if current.lease_token != token:
                        raise AppError(409, "asset_lease_lost", "素材任务执行权已失效")
                    if db.get(Asset, asset_data["id"]) is None:
                        try:
                            with db.begin_nested():
                                db.add(Asset(**asset_data))
                                db.flush()
                        except IntegrityError:
                            existing = db.get(Asset, asset_data["id"])
                            if existing is None or existing.sha256 != asset_data["sha256"]:
                                raise
                    _lease_update(db, task, token, status="succeeded", asset_id=asset_data["id"], result=metadata, timings=timings, error=None, failures=0, lease_token=None, lease_until=None)
            logger.info("asset_retrieved task_id=%s remote_job_id=%s ready=%s duration_ms=%s", task.id, task.remote_job_id, asset_data is not None, timings["fetchMs"])
            return True
    except Exception as error:
        code = error.code if isinstance(error, AppError) else "asset_worker_error"
        message = error.message if isinstance(error, AppError) else "素材任务处理失败，已保留原请求和任务记录"
        details = {key: value for key, value in (error.details if isinstance(error, AppError) else {}).items() if key in {"method", "errorType", "elapsedMs", "httpStatus", "errno", "winerror", "rpcCode", "tool", "field", "missing", "unsupported"}}
        logger.error("asset_task_failed task_id=%s remote_job_id=%s code=%s submission_uncertain=%s details=%s", task.id, task.remote_job_id, code, sending, json.dumps(details, ensure_ascii=False), exc_info=not isinstance(error, AppError))
        if code == "asset_lease_lost":
            return False
        failures = task.failures + 1
        if sending and task.remote_job_id:
            status = "queued"
            message = "已取得素材任务 ID，将继续查询原任务"
        elif sending:
            status = "submission_unknown"
            message = "素材提交未获得可靠结果；不能自动重复提交，请确认原任务 ID"
        elif code in {"asset_mcp_contract", "asset_audio_plan_mismatch", "asset_video_aspect_ratio"}:
            status = "blocked"
        elif code in {"asset_result_invalid", "asset_result_size", "asset_result_hash", "asset_image_invalid", "asset_audio_invalid", "asset_format"}:
            status = "fetch_blocked"
        elif failures >= settings.asset_read_retries:
            status = "read_failed"
        else:
            status = task.status
        with sessions() as db:
            _lease_update(db, task, token, status=status, remote_job_id=task.remote_job_id, failures=failures, error={"code": code, "message": message, "details": details}, lease_token=None, lease_until=None, next_poll_at=now() + timedelta(seconds=min(300, settings.asset_poll_seconds * 2**min(failures, 5))))
        return False


def material_rows(db, job_id):
    return db.execute(select(GenerationMaterial, AssetGenerationTask).join(AssetGenerationTask, AssetGenerationTask.id == GenerationMaterial.task_id).where(GenerationMaterial.job_id == job_id).order_by(GenerationMaterial.page_id, GenerationMaterial.slot_id)).all()


def task_views(db, job_id):
    rows = []
    for link, task in material_rows(db, job_id):
        queue = task.progress.get("queue_position")
        result = task.result or {}
        rows.append({"id": task.id, "pageId": link.page_id, "slotId": link.slot_id, "objectId": link.requirement["objectId"], "purpose": link.requirement["purpose"], "kind": task.kind, "status": task.status, "stage": str(task.progress.get("stage") or ""), "queuePosition": queue if isinstance(queue, int) and not isinstance(queue, bool) and queue >= 0 else None, "remoteJobId": task.remote_job_id, "requestHash": task.request_hash, "attempt": task.attempt, "error": (task.error or {}).get("message"), "timings": {"submitMs": None, "queueMs": None, "generationMs": None, "fetchMs": None, **task.timings}, "assetId": task.asset_id, "artifact": {key: result[key] for key in ("sha256", "mediaType", "sizeBytes", "width", "height", "durationSeconds") if key in result}, "fileUrl": f"/api/generations/{job_id}/materials/{task.id}/file" if task.status == "succeeded" else None})
    return rows


def resume_task(db, task, settings, *, regenerate=False):
    if task.lease_until and task.lease_until > now():
        raise AppError(409, "asset_task_busy", "素材任务仍在执行，请稍后刷新")
    if task.status == "succeeded" or task.status in POLLABLE:
        return
    if task.status == "submission_unknown":
        restored = _restore_submission(task, settings)
        if restored is None:
            raise AppError(409, "asset_submission_unknown", "请先在素材服务确认原任务 ID，不能直接重新提交")
        task.remote_job_id = _remote_id(restored["remoteJobId"])
        task.timings, task.status = restored["timings"], "queued"
    elif task.status == "failed":
        if not regenerate:
            raise AppError(409, "asset_regeneration_required", "远端生成已失败，需要明确选择重新生成")
        if task.attempt >= 6:
            raise AppError(409, "asset_attempt_limit", "素材重新生成已达上限，请调整需求后新建任务")
        history = list(task.progress.get("attemptHistory", []))
        history.append({"remoteJobId": task.remote_job_id, "error": task.error, "timings": task.timings, "result": task.result, "submittedArguments": copy.deepcopy(task.submitted_arguments), "toolSchema": copy.deepcopy(task.tool_schema)})
        task.progress = {"attemptHistory": history}
        task.remote_job_id, task.result = None, None
        task.timings, task.status = {}, "prepared"
    elif task.status in RETRYABLE:
        task.status = "retrieving" if task.remote_job_id and task.progress.get("status") == "completed" else "queued" if task.remote_job_id else "prepared"
    else:
        raise AppError(409, "asset_task_state", "当前素材任务不能恢复")
    task.failures, task.error = 0, None
    task.lease_token, task.lease_until, task.dispatched_at = None, None, None
    task.next_poll_at, task.updated_at = now(), now()


def coordinate_materials(job_id, settings, sessions):
    """Short coordinator ticks never wait for a remote GPU queue."""
    from app.services.generation.planning import load_native_preflight
    from app.services.templates.snapshots import load_snapshot

    with sessions() as db:
        job = db.scalar(select(GenerationJob).where(GenerationJob.id == job_id).with_for_update())
        if job is None or job.status not in {"awaiting_assets", "awaiting_assembly"} or job.lease_until and job.lease_until > now():
            return False
        observed_status = job.status
        job.lease_until = now() + timedelta(seconds=settings.asset_task_lease_seconds)
        job.updated_at = now()
        observed = job.updated_at
        db.commit()
    try:
        with sessions() as db:
            job = db.get(GenerationJob, job_id)
            _, bindings, scanned = load_snapshot(job.template_input, settings)
            _, preflight = load_native_preflight(job, bindings, scanned, settings, db, require_assets=False)
            ensure_material_tasks(db, job, preflight, settings)
            views = task_views(db, job_id)
            expected = sum(len(page.pendingMedia) for page in preflight.pages)
            ready = len(views) == expected and all(view["status"] == "succeeded" for view in views)
            next_status = "queued" if ready else "awaiting_assets"
            next_stage = "material-finalization" if ready else "materials"
            state = copy.deepcopy(job.native_planning)
            state["materialTasks"] = views
            changed = db.execute(update(GenerationJob).where(GenerationJob.id == job_id, GenerationJob.status == observed_status, GenerationJob.updated_at == observed, GenerationJob.lease_until >= now()).values(status=next_status, stage=next_stage, native_planning=state, report={**(job.report or {}), "materialTasks": views, "assetsReady": ready, "materialServiceConfigured": bool(settings.asset_mcp_url), "message": "素材已保存，正在嵌入并核对原生课件" if ready else "正在生成和取回素材" if settings.asset_mcp_url else "素材需求已保存，素材服务尚未配置"}, lease_until=None, dispatched_at=None if ready else now(), updated_at=now()))
            if changed.rowcount != 1:
                db.rollback()
                return False
            db.commit()
            return True
    except Exception as error:
        code = error.code if isinstance(error, AppError) else "asset_coordination_failed"
        message = error.message if isinstance(error, AppError) else "素材关联恢复失败，已保留任务与产物"
        logger.error("asset_coordination_failed job_id=%s code=%s", job_id, code, exc_info=not isinstance(error, AppError))
        with sessions() as db:
            current = db.get(GenerationJob, job_id)
            db.execute(update(GenerationJob).where(GenerationJob.id == job_id, GenerationJob.status == observed_status, GenerationJob.updated_at == observed).values(lease_until=None, report={**((current.report or {}) if current else {}), "message": message, "errorCode": code}, dispatched_at=now(), updated_at=now()))
            db.commit()
        return False
