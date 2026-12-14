import base64
import hashlib
import io
import json
import re
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.errors import AppError
from app.core.settings import APP_ROOT
from app.core.storage import LocalStorage
from app.repositories.models import Asset
from app.schemas import AssetRef


def builtin_library():
    root = APP_ROOT / "definitions/assets/classroom"
    items = []
    for entry in json.loads((root / "manifest.json").read_text("utf-8")):
        path = root / entry["file"]
        payload = path.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        ref = AssetRef(
            id="builtin_" + digest[:24],
            sha256=digest,
            mediaType="image/svg+xml",
            source="项目原创课堂矢量素材 1.0.0",
            license="项目原创素材，允许随本项目展示及导出",
            allowedUses=["display", "export"],
        )
        items.append({**entry, "path": path, "payload": payload, "asset": ref})
    return items


def match_builtin(query):
    query = query.lower()
    scored = []
    for item in builtin_library():
        score = sum(
            1
            for tag in item["tags"]
            if (re.search(r"\b" + re.escape(tag) + r"\b", query) if tag.isascii() else tag in query)
        )
        if score:
            scored.append((score, item))
    return max(scored, key=lambda pair: pair[0])[1] if scored else None


def register_builtin(db, ref, settings):
    item = next((entry for entry in builtin_library() if entry["asset"].id == ref.id), None)
    if item is None:
        return None
    if item["asset"].sha256 != ref.sha256:
        raise AppError(409, "asset_hash_mismatch", "内置素材版本不匹配")
    key = f"data/assets/workspace/{ref.id}/original.svg"
    LocalStorage(settings.data_root).publish(key, item["payload"])
    existing = db.get(Asset, ref.id)
    if existing is None:
        db.add(Asset(id=ref.id, storage_key=key, sha256=ref.sha256, media_type=ref.mediaType))
        db.flush()
    elif existing.sha256 != ref.sha256:
        raise AppError(409, "asset_hash_mismatch", "素材记录与文件不一致")
    return f"data:image/svg+xml;base64,{base64.b64encode(item['payload']).decode()}"


def reference_asset(db, asset_id, settings):
    builtin = next((entry for entry in builtin_library() if entry["asset"].id == asset_id), None)
    if builtin:
        register_builtin(db, builtin["asset"], settings)
        return builtin["asset"].model_dump(mode="json")
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise AppError(404, "asset_missing", "图片素材不存在")
    if not asset.media_type.startswith("image/"):
        raise AppError(422, "image_format", "该素材不是图片")
    return AssetRef(
        id=asset.id,
        sha256=asset.sha256,
        mediaType=asset.media_type,
        source="共享工作空间上传素材",
        license="用户上传，使用者需确认素材使用权",
        allowedUses=["display", "export"],
    ).model_dump(mode="json")


def upload_image(payload, db, settings):
    if not payload or len(payload) > settings.material_max_bytes:
        raise AppError(413, "image_size", "图片为空或超过上传大小限制")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(payload)) as source:
                if (
                    source.format not in {"PNG", "JPEG", "WEBP"}
                    or source.width * source.height > 24_000_000
                ):
                    raise AppError(
                        422, "image_format", "请使用不超过 2400 万像素的 PNG、JPEG 或 WebP 图片"
                    )
                image = ImageOps.exif_transpose(source).convert("RGBA")
                image.thumbnail((4096, 4096))
                output = io.BytesIO()
                image.save(output, format="PNG")
        data = output.getvalue()
    except (
        UnidentifiedImageError,
        OSError,
        Image.DecompressionBombWarning,
        Image.DecompressionBombError,
    ):
        raise AppError(422, "image_format", "图片无法安全读取") from None
    digest = hashlib.sha256(data).hexdigest()
    asset_id = "img_" + digest[:28]
    key = f"data/assets/workspace/{asset_id}/original.png"
    LocalStorage(settings.data_root).publish(key, data)
    if db.get(Asset, asset_id) is None:
        db.add(Asset(id=asset_id, storage_key=key, sha256=digest, media_type="image/png"))
        db.commit()
    return reference_asset(db, asset_id, settings)
