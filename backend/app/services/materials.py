import base64
import json
import os
import subprocess
import sys
from pathlib import Path

from app.core.errors import AppError
from app.core.storage import LocalStorage
from app.repositories.models import Asset, Material
from app.services.documents import new_id


def import_material(filename, payload, settings, db):
    suffix = Path(filename).suffix.lower()
    if suffix not in {".docx", ".pdf", ".txt", ".md"}:
        raise AppError(422, "unsupported_material", "请上传 DOCX、文本型 PDF、TXT 或 Markdown")
    if not payload or len(payload) > settings.material_max_bytes:
        raise AppError(413, "material_size", "文件为空或超过上传大小上限")
    material_id = new_id()
    storage = LocalStorage(settings.data_root)
    key = f"data/materials/{material_id}/original{suffix}"
    digest = storage.publish(key, payload)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("LLM_", "DATABASE_", "REDIS_", "POSTGRES_"))
    }
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        process = subprocess.run(
            [sys.executable, "-m", "app.services.material_parser", str(storage.path(key)), suffix],
            capture_output=True,
            timeout=settings.material_parse_timeout_seconds,
            env=env,
            cwd=Path(__file__).resolve().parents[2],
        )
    except subprocess.TimeoutExpired:
        raise AppError(422, "material_timeout", "解析超时，请拆分文件后重试") from None
    try:
        parsed = json.loads(process.stdout)
    except (ValueError, UnicodeError):
        raise AppError(422, "material_invalid", "解析失败，请检查文件或拆分资料") from None
    if process.returncode or "error" in parsed:
        raise AppError(422, "material_invalid", parsed.get("error", "文件解析失败"))
    for block in parsed["blocks"]:
        old_id = block["id"]
        block["id"] = f"{material_id}_{old_id}"
        image = parsed["images"].get(old_id)
        if image:
            asset_id = new_id()
            image_key = f"data/assets/materials/{material_id}/{asset_id}.png"
            image_hash = storage.publish(image_key, base64.b64decode(image))
            db.add(
                Asset(id=asset_id, storage_key=image_key, sha256=image_hash, media_type="image/png")
            )
            block.update(assetId=asset_id, sha256=image_hash, mediaType="image/png")
    del parsed["images"]
    material = Material(
        id=material_id,
        filename=Path(filename.replace("\\", "/")).name[:255],
        storage_key=key,
        sha256=digest,
        status="needs_review" if parsed["report"]["issues"] else "ready",
        parsed=parsed,
    )
    db.add(material)
    db.commit()
    return material
