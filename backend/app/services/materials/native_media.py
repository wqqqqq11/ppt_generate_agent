"""Prepare immutable native media inputs and real video posters after retrieval."""

import io
import json
import logging
import math
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path

from PIL import Image
from filelock import FileLock, Timeout
from sqlalchemy.exc import IntegrityError

from app.core.errors import AppError
from app.core.identifiers import digest
from app.core.storage import LocalStorage
from app.repositories.models import Asset
from app.schemas.assets import AssetRef, PreparedMedia
from app.services.generation.media import duration_window

logger = logging.getLogger("ppt_agent.native_media")


def media_bytes(reference, db, settings):
    if not {"display", "export"}.issubset(reference.allowedUses):
        raise AppError(422, "native_media_use", "媒体素材未获显示和导出许可")
    asset = db.get(Asset, reference.id)
    if asset is None or (asset.sha256, asset.media_type) != (reference.sha256, reference.mediaType):
        raise AppError(409, "native_media_missing", "音视频或封面登记与快照不一致")
    try:
        data = LocalStorage(settings.data_root).path(asset.storage_key).read_bytes()
    except OSError as error:
        raise AppError(409, "native_media_missing", "音视频或封面原件缺失，任务及已取回结果仍保留") from error
    if digest(data) != asset.sha256:
        raise AppError(409, "native_media_hash", "音视频或封面原件指纹不一致")
    return data


def _execute(arguments, settings):
    try:
        result = subprocess.run(arguments, capture_output=True, timeout=settings.native_media_timeout_seconds, check=False)
    except FileNotFoundError as error:
        raise AppError(503, "native_media_processor_missing", "媒体处理程序未配置，请安装或配置 FFmpeg 与 FFprobe；素材任务和产物已保留") from error
    except (OSError, subprocess.TimeoutExpired) as error:
        raise AppError(422, "native_media_processing", "媒体读取超时或执行失败，原素材已保留", errorType=type(error).__name__) from error
    if result.returncode:
        logger.warning("native_media_process_failed executable=%s returncode=%s stderr=%s", Path(arguments[0]).name, result.returncode, result.stderr.decode("utf-8", errors="replace").strip()[:2000])
        raise AppError(422, "native_media_processing", "音视频无法完整读取或提取封面，未发布课件")
    return result.stdout


def _reference(asset):
    return AssetRef(id=asset.id, sha256=asset.sha256, mediaType=asset.media_type, source="素材生成服务", license="AI 生成素材，使用者需核对教学内容及使用权", allowedUses=["display", "export"])


def _register_asset(db, asset_id, key, sha, media_type):
    asset = db.get(Asset, asset_id)
    if asset is None:
        try:
            with db.begin_nested():
                asset = Asset(id=asset_id, sha256=sha, storage_key=key, media_type=media_type)
                db.add(asset)
                db.flush()
        except IntegrityError:
            asset = db.get(Asset, asset_id)
            if asset is None or (asset.sha256, asset.media_type) != (sha, media_type):
                raise
    elif (asset.sha256, asset.media_type) != (sha, media_type):
        raise AppError(409, "native_media_asset", "媒体兼容副本登记与原件不一致")
    return asset


def _probe(source, kind, settings):
    raw = _execute([settings.native_ffprobe, "-v", "error", "-show_entries", "format=duration,format_name:stream=codec_type,codec_name,width,height,duration,pix_fmt", "-of", "json", str(source)], settings)
    try:
        observed = json.loads(raw)
        duration = float(observed["format"]["duration"])
        streams = observed["streams"]
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("Missing duration")
        selected = next(item for item in streams if item["codec_type"] == kind)
        return observed, duration, streams, selected
    except (ValueError, KeyError, TypeError, StopIteration) as error:
        raise AppError(422, "native_media_probe", "素材缺少有效的时长或对应音视频轨道") from error


def prepare_native_media(requirement, slot, asset, db, settings):
    locks = settings.data_root / "tmp" / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(str(locks / f"native-media-{asset.sha256}.lock"), timeout=settings.native_media_timeout_seconds):
            return _prepare_native_media(requirement, slot, asset, db, settings)
    except Timeout as error:
        raise AppError(503, "native_media_busy", "该素材的兼容副本正在准备，原任务与产物仍保留，可稍后恢复课件生成") from error


def _prepare_native_media(requirement, slot, asset, db, settings):
    reference = _reference(asset)
    data = media_bytes(reference, db, settings)
    extension = ".mp4" if requirement.kind == "video" else ".wav"
    storage = LocalStorage(settings.data_root)
    cache_key = f"data/native-media/{asset.sha256}/prepared-2.json"
    cache = storage.path(cache_key)
    poster_data = None
    if cache.is_file():
        try:
            metadata = json.loads(cache.read_bytes())
            if metadata["sha256"] != asset.sha256:
                raise ValueError("Media cache fingerprint mismatch")
            if not isinstance(metadata["durationSeconds"], (int, float)) or isinstance(metadata["durationSeconds"], bool) or not math.isfinite(metadata["durationSeconds"]) or metadata["durationSeconds"] <= 0 or not {"width", "height"}.issubset(metadata):
                raise ValueError("Invalid prepared media metadata")
            if requirement.kind == "video":
                poster_data = storage.path(metadata["posterKey"]).read_bytes()
                if digest(poster_data) != metadata["posterSha256"]:
                    raise ValueError("Poster cache fingerprint mismatch")
            if metadata.get("compatibleKey") and digest(storage.path(metadata["compatibleKey"]).read_bytes()) != metadata["compatibleSha256"]:
                raise ValueError("Compatible media fingerprint mismatch")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise AppError(409, "native_media_cache", "媒体准备缓存缺失或损坏，原始素材仍保留") from error
    else:
        temporary = settings.data_root / "tmp"
        temporary.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="native-media-", dir=temporary) as folder:
            source = Path(folder) / ("source" + extension)
            source.write_bytes(data)
            observed, duration, streams, selected = _probe(source, requirement.kind, settings)
            metadata = {"sha256": asset.sha256, "durationSeconds": duration, "width": None, "height": None}
            compatible = selected["codec_name"] == "h264" and selected.get("pix_fmt") in {"yuv420p", "yuvj420p"} and all(item["codec_type"] != "audio" or item["codec_name"] in {"aac", "mp3"} for item in streams) if requirement.kind == "video" else selected["codec_name"] == "pcm_s16le" and "wav" in observed["format"].get("format_name", "").split(",")
            if not compatible:
                converted = Path(folder) / ("compatible" + extension)
                encoding = ["-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-vf", "scale=ceil(iw/2)*2:ceil(ih/2)*2", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"] if requirement.kind == "video" else ["-map", "0:a:0", "-vn", "-c:a", "pcm_s16le"]
                _execute([settings.native_ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(source), *encoding, "-map_metadata", "-1", "-y", str(converted)], settings)
                source = converted
                observed, duration, streams, selected = _probe(source, requirement.kind, settings)
                compatible_data = source.read_bytes()
                compatible_sha = digest(compatible_data)
                compatible_key = f"data/native-media/{asset.sha256}/compatible-{compatible_sha}{extension}"
                storage.publish(compatible_key, compatible_data)
                metadata.update(compatibleKey=compatible_key, compatibleSha256=compatible_sha, durationSeconds=duration)
            if requirement.kind == "video":
                if selected["codec_name"] != "h264" or selected.get("pix_fmt") not in {"yuv420p", "yuvj420p"} or any(item["codec_type"] == "audio" and item["codec_name"] not in {"aac", "mp3"} for item in streams):
                    raise AppError(422, "native_media_codec", "视频兼容副本未达到原生与浏览器播放要求")
                poster = Path(folder) / "poster.png"
                _execute([settings.native_ffmpeg, "-nostdin", "-v", "error", "-i", str(source), "-map", "0:v:0", "-frames:v", "1", "-vf", "scale=min(1920\\,iw):-2", "-y", str(poster)], settings)
                try:
                    poster_data = poster.read_bytes()
                    with Image.open(io.BytesIO(poster_data)) as image:
                        image.verify()
                except (OSError, ValueError) as error:
                    raise AppError(422, "native_media_poster", "无法读取视频真实封面") from error
                poster_sha = digest(poster_data)
                poster_key = f"data/native-media/{asset.sha256}/{poster_sha}.png"
                storage.publish(poster_key, poster_data)
                metadata.update(width=selected["width"], height=selected["height"], posterKey=poster_key, posterSha256=poster_sha)
            elif selected["codec_name"] != "pcm_s16le" or "wav" not in observed["format"].get("format_name", "").split(","):
                raise AppError(422, "native_media_codec", "音频须为可供原生及浏览器播放的 PCM WAV 文件")
            _execute([settings.native_ffmpeg, "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode", "-i", str(source), "-map", "0:a?", "-map", "0:v?", "-f", "null", "-"], settings)
        storage.publish(cache_key, json.dumps(metadata, sort_keys=True).encode())
    window = duration_window(slot)
    if window and window["nativeMaxSeconds"] is not None and metadata["durationSeconds"] > window["nativeMaxSeconds"] + 0.1:
        raise AppError(422, "native_media_duration", "实际素材时长超过模板显式播放窗口，未截断或替换为示例媒体", slotId=slot.id, actualSeconds=metadata["durationSeconds"], durationWindow=window)
    poster_reference = None
    source_reference = None
    if metadata.get("compatibleKey"):
        source_reference = reference
        compatible_asset = _register_asset(db, "native-" + metadata["compatibleSha256"][:32], metadata["compatibleKey"], metadata["compatibleSha256"], reference.mediaType)
        reference = _reference(compatible_asset)
    if poster_data is not None:
        poster_id = "poster-" + metadata["posterSha256"][:32]
        poster_asset = _register_asset(db, poster_id, metadata["posterKey"], metadata["posterSha256"], "image/png")
        poster_reference = _reference(poster_asset)
    return PreparedMedia(slotId=requirement.slotId, objectId=requirement.objectId, kind=requirement.kind, sourceIndex=requirement.sourceIndex, asset=reference, sourceAsset=source_reference, durationSeconds=metadata["durationSeconds"], width=metadata["width"], height=metadata["height"], poster=poster_reference)
