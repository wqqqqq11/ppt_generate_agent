"""Read registered textbooks and freeze one unit's sources for a generation job."""

import hashlib
import io
import json
import logging
import re
from pathlib import Path

import pdfplumber
from sqlalchemy import select
from sqlalchemy import text as sql_text

from app.core.errors import AppError
from app.core.storage import LocalStorage
from app.repositories.models import (
    Material,
    TextbookImage,
    TextbookImageEmbedding,
    TextbookLibrary,
)
from app.schemas.generation import TextbookUnitView, TextbookView
from app.services.textbooks.images import read_manifest, register_textbook

logger = logging.getLogger("ppt_agent.textbooks")
MODEL_ID = "Qwen/Qwen3-VL-Embedding-2B"
SUBJECTS = {
    "english": "英语",
    "math": "数学",
    "mathematics": "数学",
    "chinese": "语文",
    "science": "科学",
    "music": "音乐",
    "art": "美术",
    "pe": "体育",
    "ethics": "道德与法治",
}
GRADES = {f"grade-{index:02d}": f"{name}年级" for index, name in enumerate("一二三四五六", 1)}
VOLUMES = {"upper": "上册", "lower": "下册"}


def _safe_file(root: Path, relative: str) -> Path:
    parts = relative.replace("\\", "/").split("/")
    if not parts or any(part in {"", ".", ".."} or ":" in part for part in parts):
        raise AppError(422, "textbook_path", "教材清单包含不安全的文件路径")
    path = root
    for part in parts:
        path /= part
        if path.is_symlink() or path.is_junction():
            raise AppError(422, "textbook_path", "教材目录不能包含链接")
    if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        raise AppError(
            422,
            "textbook_source_missing",
            "教材原件尚未放入资料库，请联系管理员补齐 PDF 和 Markdown",
        )
    return path


def _manifest(book, settings):
    segments = (book.subject, book.grade, book.volume)
    if any(not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", item) for item in segments):
        raise AppError(422, "textbook_path", "教材登记目录无效")
    relative = "/".join((*segments, "manifest.json"))
    manifest_path = _safe_file(settings.library_root, relative)
    try:
        manifest = read_manifest(manifest_path)
    except (ValueError, OSError) as error:
        raise AppError(422, "textbook_manifest", "教材清单无法读取，请重新核对资料库") from error
    if (
        manifest.version_id != book.id
        or manifest.source.model_dump(mode="json") != book.source
        or {unit.unit: unit.model_dump(mode="json") for unit in manifest.units} != book.units
        or manifest.libraryId != book.library_key
        or (manifest.textbook.subject, manifest.textbook.gradeId, manifest.textbook.volumeId)
        != segments
        or manifest.textbook.publisher != book.publisher
        or manifest.textbook.edition != book.edition
    ):
        raise AppError(409, "textbook_version", "教材清单与已入库版本不一致，请先重新导入素材")
    root = manifest_path.parent
    _safe_file(root, manifest.source.pdfFile)
    if manifest.source.markdownFile:
        _safe_file(root, manifest.source.markdownFile)
    return root, manifest


def _images(db, book_id, profile=""):
    query = (
        select(TextbookImage, TextbookImageEmbedding.profile)
        .join(TextbookImageEmbedding, TextbookImageEmbedding.asset_id == TextbookImage.asset_id)
        .where(TextbookImage.library_id == book_id, TextbookImageEmbedding.model == MODEL_ID)
        .order_by(TextbookImage.source_id, TextbookImageEmbedding.profile)
    )
    if profile:
        query = query.where(TextbookImageEmbedding.profile == profile)
    by_unit: dict[str, list] = {}
    for image, version in db.execute(query):
        by_unit.setdefault(image.unit, []).append((image, version))
    return by_unit


def _profile_error(rows):
    if len({version for _, version in rows}) > 1:
        return "本单元素材含有多个向量版本，请管理员配置 TEXTBOOK_EMBEDDING_PROFILE"
    return None


def textbook_catalog(db, settings):
    result = []
    for book in db.scalars(
        select(TextbookLibrary).order_by(
            TextbookLibrary.grade,
            TextbookLibrary.subject,
            TextbookLibrary.volume,
            TextbookLibrary.id,
        )
    ):
        reason = None
        try:
            _manifest(book, settings)
        except AppError as error:
            reason = error.message
            logger.warning("textbook_unavailable library_id=%s code=%s", book.id, error.code)
        images = _images(db, book.id, settings.textbook_embedding_profile)
        units = []
        for code, info in sorted(book.units.items()):
            rows = images.get(code, [])
            count = len({row.asset_id for row, _ in rows})
            unavailable = reason or _profile_error(rows)
            units.append(
                TextbookUnitView(
                    code=code,
                    title=info["title"],
                    pdfPageStart=info["pdfPageStart"],
                    pdfPageEnd=info["pdfPageEnd"],
                    imageCount=count,
                    available=unavailable is None,
                    unavailableReason=unavailable,
                )
            )
        result.append(
            TextbookView(
                id=book.id,
                title=book.title,
                subject=book.subject,
                subjectLabel=SUBJECTS.get(book.subject, book.subject),
                grade=book.grade,
                gradeLabel=GRADES.get(book.grade, book.grade),
                volume=book.volume,
                volumeLabel=VOLUMES.get(book.volume, book.volume),
                publisher=book.publisher,
                edition=book.edition,
                units=units,
            )
        )
    return result


def _source_bytes(path, expected):
    try:
        with path.open("rb") as file:
            payload = file.read(100 * 1024 * 1024 + 1)
    except OSError as error:
        raise AppError(
            422, "textbook_source_unreadable", "教材原件无法读取，请检查资料库文件权限"
        ) from error
    if len(payload) > 100 * 1024 * 1024 or hashlib.sha256(payload).hexdigest() != expected:
        raise AppError(
            409,
            "textbook_source_changed",
            "教材文件大小超限或内容与入库版本不一致，请重新核对清单和原件",
        )
    return payload


def _read_source(root, source):
    pdf = _source_bytes(_safe_file(root, source.pdfFile), source.pdfSha256)
    if source.markdownFile and source.markdownSha256:
        _source_bytes(_safe_file(root, source.markdownFile), source.markdownSha256)
    return pdf


def register_textbook_source(db, manifest, settings):
    book = register_textbook(db, manifest)
    root, source_manifest = _manifest(book, settings)
    _read_source(root, source_manifest.source)
    return {"library_id": book.id, "units": len(book.units)}


def unit_request_prompt(label):
    return f"{label}。依据所选单元原文和指定逻辑页数规划教学目标、内容及活动，教材知识陈述应有对应页码和原文依据。"


def prepare_textbook(db, request, settings):
    """Called under the workspace lock; no client paths or source text are trusted."""
    if request.materialIds or request.prompt:
        raise AppError(422, "textbook_input", "选择教材单元时无需另传教学需求或上传资料")
    if db.get_bind().dialect.name == "postgresql":
        # Share the importer's lock so book metadata and image scope form one snapshot.
        db.execute(sql_text("SELECT pg_advisory_xact_lock(384576944718)"))
    selection = request.textbook
    book = db.get(TextbookLibrary, selection.libraryId)
    if book is None:
        raise AppError(404, "textbook_missing", "所选教材不存在，请刷新教材目录")
    unit = book.units.get(selection.unit)
    if unit is None:
        raise AppError(422, "textbook_unit", "所选单元不属于该教材")
    root, manifest = _manifest(book, settings)
    rows = _images(db, book.id, settings.textbook_embedding_profile).get(selection.unit, [])
    reason = _profile_error(rows)
    if reason:
        raise AppError(409, "textbook_profile", reason)
    profile = rows[0][1] if rows else None
    image_snapshot: dict[str, dict] = {}
    for row, _profile in rows:
        image_snapshot.setdefault(
            row.asset_id,
            {
                "assetId": row.asset_id,
                "pdfPage": row.pdf_page,
                "printedPage": row.printed_page,
                "sourcePath": row.source_path,
            },
        )
    metadata = {
        "libraryId": book.id,
        "title": book.title,
        "subject": book.subject,
        "grade": book.grade,
        "volume": book.volume,
        "publisher": book.publisher,
        "edition": book.edition,
        "unit": selection.unit,
        "unitTitle": unit["title"],
        "profile": profile,
        "source": book.source,
        "location": unit,
        "images": list(image_snapshot.values()),
        "parserVersion": "textbook-unit-v1",
    }
    identity = hashlib.sha256(
        json.dumps(metadata, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    material_id = "tu_" + identity[:36]
    material = db.get(Material, material_id)
    if material is None:
        pdf = _read_source(root, manifest.source)
        blocks = []
        try:
            with pdfplumber.open(io.BytesIO(pdf)) as document:
                if len(document.pages) != manifest.source.pdfPageCount:
                    raise AppError(422, "textbook_pages", "教材 PDF 页数与清单不一致")
                for number in range(unit["pdfPageStart"], unit["pdfPageEnd"] + 1):
                    text = (document.pages[number - 1].extract_text() or "").strip()
                    if not text:
                        raise AppError(
                            422,
                            "textbook_text_missing",
                            f"教材 PDF 第 {number} 页缺少可提取文字，请先完成文字识别并重新登记教材",
                        )
                    printed = unit.get("printedPageStart")
                    location = f"PDF 第 {number} 页"
                    if printed is not None:
                        location += f" / 课本第 {printed + number - unit['pdfPageStart']} 页"
                    blocks.append(
                        {
                            "id": f"{material_id}_p{number}",
                            "type": "text",
                            "text": text,
                            "location": location,
                        }
                    )
        except AppError:
            raise
        except Exception as error:
            logger.exception("textbook_parse_failed library_id=%s unit=%s", book.id, selection.unit)
            raise AppError(
                422, "textbook_parse", "教材正文读取失败，请联系管理员检查 PDF"
            ) from error
        length = sum(len(block["text"]) for block in blocks)
        if length > 24000:
            raise AppError(
                422, "context_limit", "本单元正文超过 24000 字，请管理员调整教材单元范围"
            )
        storage = LocalStorage(settings.data_root)
        source_key = f"data/sources/textbooks/{book.id}/original.pdf"
        storage.publish(source_key, pdf)
        parsed = {
            "blocks": blocks,
            "report": {
                "parserVersion": "textbook-unit-v1",
                "blockCount": len(blocks),
                "textLength": length,
                "issues": [],
            },
            "textbook": metadata,
        }
        key = f"data/materials/{material_id}/unit.json"
        digest = storage.publish(key, json.dumps(parsed, ensure_ascii=False).encode())
        material = Material(
            id=material_id,
            filename=f"{book.title} · {selection.unit} {unit['title']}"[:255],
            storage_key=key,
            sha256=digest,
            status="ready",
            parsed=parsed,
        )
        db.add(material)
        db.flush()
    label = f"{GRADES.get(book.grade, book.grade)}{SUBJECTS.get(book.subject, book.subject)}{VOLUMES.get(book.volume, book.volume)} · {selection.unit} {unit['title']}"
    prompt = unit_request_prompt(label)
    logger.info(
        "textbook_snapshot_ready library_id=%s unit=%s material_id=%s image_count=%s profile=%s",
        book.id,
        selection.unit,
        material.id,
        len(image_snapshot),
        profile,
    )
    return request.model_copy(
        update={
            "prompt": prompt,
            "materialIds": [material.id],
            "sourceMode": "strict",
            "acceptPartial": False,
        }
    )
