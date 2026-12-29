"""Process-local offline model and retrieval against a job's frozen unit scope."""

import base64
import hashlib
import io
import logging
from functools import lru_cache
from threading import RLock

from PIL import Image
from sqlalchemy import func, select

from app.core.errors import AppError
from app.core.storage import LocalStorage
from app.repositories.models import Asset, TextbookImageEmbedding
from app.services.textbooks.embedding import LocalQwenEmbedder, checked_vector

logger = logging.getLogger("ppt_agent.textbooks.retrieval")
# The process-local embedder and its processor are shared by page workers.
_MODEL_LOCK = RLock()


@lru_cache(maxsize=1)
def _embedder(model_dir, device):
    return LocalQwenEmbedder(model_dir, device=device)


def warmup_textbook_model(settings):
    with _MODEL_LOCK:
        embedder = _embedder(settings.textbook_model_dir, settings.textbook_embedding_device)
        if (
            settings.textbook_embedding_profile
            and embedder.profile != settings.textbook_embedding_profile
        ):
            raise ValueError("TEXTBOOK_EMBEDDING_PROFILE 与当前本地模型不一致")
        profile = embedder.profile
        embedder.warmup()
    logger.info(
        "textbook_model_ready profile=%s device=%s", profile, settings.textbook_embedding_device
    )


def retrieve_planned_visuals(db, visual_groups, snapshot, settings):
    if db.get_bind().dialect.name != "postgresql":
        raise AppError(503, "textbook_vector_db", "教材图片检索需要 PostgreSQL 与 pgvector")
    try:
        with _MODEL_LOCK:
            embedder = _embedder(settings.textbook_model_dir, settings.textbook_embedding_device)
            if embedder.profile != snapshot["profile"]:
                raise AppError(
                    409,
                    "textbook_profile_changed",
                    "当前向量模型与素材入库版本不一致，请使用原模型环境或重新入库后新建任务",
                )
    except (ValueError, RuntimeError, ImportError, OSError) as error:
        logger.exception("textbook_model_unavailable")
        raise AppError(
            503,
            "textbook_model_unavailable",
            "本地图片向量模型尚未就绪，请检查模型目录、依赖及教材生成 Worker",
        ) from error
    origins = {item["assetId"]: item for item in snapshot["images"]}
    scope = (
        select(Asset, TextbookImageEmbedding)
        .join(TextbookImageEmbedding, TextbookImageEmbedding.asset_id == Asset.id)
        .where(Asset.id.in_(origins), TextbookImageEmbedding.profile == snapshot["profile"])
    )
    count = db.scalar(select(func.count()).select_from(scope.subquery()))
    if count != len(origins):
        raise AppError(
            409, "textbook_snapshot_missing", "本轮固定的教材图片向量已缺失，请恢复素材版本后重试"
        )
    refs, encoded, report, cache = {}, {}, [], {}
    storage = LocalStorage(settings.data_root)
    for index, visuals in enumerate(visual_groups, 1):
        for visual in visuals:
            query = f"{visual.subject}. {visual.query}".strip()
            if query not in cache:
                try:
                    with _MODEL_LOCK:
                        vector = checked_vector(embedder.embed_text(query))
                except Exception as error:
                    logger.exception("textbook_query_failed page=%s", index)
                    raise AppError(
                        503,
                        "textbook_embedding_failed",
                        "图片检索向量化失败，请检查本地模型 Worker 日志",
                    ) from error
                distance = TextbookImageEmbedding.embedding.cosine_distance(vector)
                hit = db.execute(
                    scope.add_columns(distance).order_by(distance, Asset.id).limit(1)
                ).first()
                cache[query] = (hit[0], 1.0 - float(hit[2])) if hit else (None, -1.0)
            asset, score = cache[query]
            visual.imageBlockId = None
            visual.assetKey = None
            record = {
                "pageIndex": index - 1,
                "query": query,
                "score": round(score, 6),
                "assetId": None,
            }
            if asset is not None and score >= settings.textbook_image_min_score:
                origin = origins[asset.id]
                if asset.id not in refs:
                    try:
                        payload = storage.path(asset.storage_key).read_bytes()
                    except OSError as error:
                        raise AppError(
                            409,
                            "textbook_asset_missing",
                            "教材图片原件缺失，请恢复受管素材目录后重试",
                        ) from error
                    if hashlib.sha256(payload).hexdigest() != asset.sha256:
                        raise AppError(409, "asset_hash_mismatch", "教材图片完整性校验失败")
                    with Image.open(io.BytesIO(payload)) as source_image:
                        width, height = source_image.size
                    refs[asset.id] = {
                        "width": width,
                        "height": height,
                        "id": asset.id,
                        "sha256": asset.sha256,
                        "mediaType": asset.media_type,
                        "source": f"{snapshot['title']} · {snapshot['unit']} · PDF 第 {origin['pdfPage']} 页"[
                            :160
                        ],
                        "license": "教材素材，使用者需确认教学展示和导出使用权",
                        "allowedUses": ["display", "export"],
                    }
                    encoded[asset.id] = (
                        f"data:{asset.media_type};base64,{base64.b64encode(payload).decode()}"
                    )
                visual.assetKey = asset.id
                record.update(
                    assetId=asset.id, pdfPage=origin["pdfPage"], sourcePath=origin["sourcePath"]
                )
            report.append(record)
            logger.info(
                "textbook_image_retrieved unit=%s page=%s asset_id=%s score=%.4f",
                snapshot["unit"],
                index,
                record["assetId"],
                score,
            )
    return refs, encoded, report
