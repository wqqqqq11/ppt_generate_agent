import hashlib
import io
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.errors import AppError
from app.core.storage import LocalStorage
from app.repositories.models import Asset
from app.schemas.document import AssetRef


def reference_asset(db, asset_id):
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise AppError(404, "asset_missing", "图片素材不存在")
    if not asset.media_type.startswith("image/"):
        raise AppError(422, "image_format", "该素材不是图片")
    return AssetRef(
        id=asset.id,
        sha256=asset.sha256,
        mediaType=asset.media_type,
        source="共享工作空间图片素材",
        license="工作空间素材，使用者需确认使用权",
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
    return reference_asset(db, asset_id)
