"""Import local textbook images and retrieve them within an explicit unit."""

import hashlib
import io
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from app.core.storage import LocalStorage
from app.repositories.models import Asset, TextbookImage, TextbookImageEmbedding, TextbookLibrary
from app.services.textbooks.embedding import ImageEmbedder, checked_vector

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}$")]
UnitCode = Annotated[str, StringConstraints(pattern=r"^unit-[0-9]{2,20}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Page = Annotated[int, Field(ge=1)]
_IMAGE_TYPES = {
    "JPEG": ("image/jpeg", "jpg"),
    "PNG": ("image/png", "png"),
    "WEBP": ("image/webp", "webp"),
}


class TextbookInfo(BaseModel):
    subject: str = Field(min_length=1, max_length=80)
    gradeId: str = Field(min_length=1, max_length=80)
    volumeId: str = Field(min_length=1, max_length=80)
    publisher: str = Field(min_length=1)
    edition: str = Field(min_length=1)


class SourceInfo(BaseModel):
    pdfFile: str = Field(min_length=1)
    pdfSha256: Digest
    pdfPageCount: Page
    markdownFile: str | None = None
    markdownSha256: Digest | None = None


class UnitInfo(BaseModel):
    unit: UnitCode
    title: str = Field(min_length=1)
    pdfPageStart: Page
    pdfPageEnd: Page
    printedPageStart: Page | None = None
    printedPageEnd: Page | None = None


class ManifestImage(BaseModel):
    id: Identifier
    path: str = Field(min_length=1, max_length=260)
    unit: UnitCode
    pdfPage: Page
    printedPage: Page | None = None
    markdownLine: Page | None = None
    section: str | None = None
    kind: Literal["image", "table"]
    sha256: Digest

    @property
    def asset_id(self) -> str:
        return "tb_" + self.sha256[:36]


class TextbookManifest(BaseModel):
    schemaVersion: Literal["1"]
    libraryId: Identifier
    kind: Literal["textbook-images"]
    title: str = Field(min_length=1)
    textbook: TextbookInfo
    source: SourceInfo
    units: list[UnitInfo] = Field(min_length=1)
    entries: list[ManifestImage]

    @property
    def version_id(self) -> str:
        return hashlib.sha256(f"{self.libraryId}\0{self.source.pdfSha256}".encode()).hexdigest()

    @model_validator(mode="after")
    def check_locations(self):
        units = {unit.unit: unit for unit in self.units}
        if len(units) != len(self.units):
            raise ValueError("清单含有重复的单元编号")
        ordered = sorted(self.units, key=lambda unit: unit.pdfPageStart)
        last_page = 0
        for unit in ordered:
            if not last_page < unit.pdfPageStart <= unit.pdfPageEnd <= self.source.pdfPageCount:
                raise ValueError(f"单元页码重叠或超出来源 PDF：{unit.unit}")
            last_page = unit.pdfPageEnd
        if len({row.id for row in self.entries}) != len(self.entries):
            raise ValueError("清单含有重复的图片 ID")
        if len({row.path.casefold() for row in self.entries}) != len(self.entries):
            raise ValueError("清单含有重复的图片路径")
        for row in self.entries:
            owner_unit = units.get(row.unit)
            if (
                owner_unit is None
                or not owner_unit.pdfPageStart <= row.pdfPage <= owner_unit.pdfPageEnd
            ):
                raise ValueError(f"图片 PDF 页码超出指定单元：{row.id}")
            if not re.fullmatch(rf"{row.unit}/[a-zA-Z0-9][a-zA-Z0-9_.-]*", row.path):
                raise ValueError(f"图片路径必须位于对应单元目录：{row.path}")
        return self


def read_manifest(path: Path) -> TextbookManifest:
    return TextbookManifest.model_validate_json(path.read_text(encoding="utf-8-sig"))


def selected_images(
    manifest: TextbookManifest, unit: str | None
) -> tuple[list[ManifestImage], int]:
    if unit is not None and unit not in {item.unit for item in manifest.units}:
        raise ValueError(f"教材清单中没有单元 {unit}")
    rows = [row for row in manifest.entries if unit is None or row.unit == unit]
    return [row for row in rows if row.kind == "image"], sum(row.kind == "table" for row in rows)


def _read_image(
    root: Path, row: ManifestImage, max_bytes: int
) -> tuple[bytes, Image.Image, str, str]:
    path = root
    for part in PurePosixPath(row.path).parts:
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"素材路径含有链接：{row.path}")
    if not path.is_file():
        raise ValueError(f"找不到清单中的图片：{row.path}")
    with path.open("rb") as file:
        payload = file.read(max_bytes + 1)
    if len(payload) > max_bytes or hashlib.sha256(payload).hexdigest() != row.sha256:
        raise ValueError(f"图片超出大小限制或哈希和清单不一致：{row.path}")
    try:
        with Image.open(io.BytesIO(payload)) as image:
            if image.format not in _IMAGE_TYPES or image.width * image.height > 24_000_000:
                raise ValueError(f"不支持的素材格式或分辨率：{row.path}")
            media_type, extension = _IMAGE_TYPES[image.format]
            return payload, ImageOps.exif_transpose(image).convert("RGB"), media_type, extension
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ValueError(f"无法解码图片：{row.path}") from error


def check_images(root: Path, rows: list[ManifestImage], max_bytes: int) -> dict[str, int]:
    for row in rows:
        _read_image(root, row, max_bytes)
    return dict(sorted(Counter(row.unit for row in rows).items()))


def _require_textbook_db(db: Session):
    if db.get_bind().dialect.name != "postgresql":
        raise ValueError("教材图片入库和检索需要 PostgreSQL 与 pgvector")
    vector = db.scalar(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
    if not vector or not db.scalar(
        text("SELECT to_regclass('textbook_image_embeddings') IS NOT NULL")
    ):
        raise ValueError("请使用安装 pgvector 的 PostgreSQL，并执行 alembic upgrade head")


@dataclass
class ImportResult:
    library_id: str
    profile: str
    images: int = 0
    encoded: int = 0
    reused: int = 0
    removed_locations: int = 0
    skipped_tables: int = 0


def register_textbook(db: Session, manifest: TextbookManifest) -> TextbookLibrary:
    """Register the source and all units without synchronizing image locations."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(384576944718)"))
    book = db.merge(
        TextbookLibrary(
            id=manifest.version_id,
            library_key=manifest.libraryId,
            title=manifest.title,
            subject=manifest.textbook.subject,
            grade=manifest.textbook.gradeId,
            volume=manifest.textbook.volumeId,
            publisher=manifest.textbook.publisher,
            edition=manifest.textbook.edition,
            source=manifest.source.model_dump(),
            units={item.unit: item.model_dump() for item in manifest.units},
        )
    )
    db.flush()
    return book


def import_images(
    db: Session,
    storage: LocalStorage,
    root: Path,
    manifest: TextbookManifest,
    embedder: ImageEmbedder,
    *,
    unit: str | None,
    max_bytes: int,
) -> ImportResult:
    _require_textbook_db(db)
    rows, skipped = selected_images(manifest, unit)
    library_id = register_textbook(db, manifest).id
    profile = embedder.profile
    result = ImportResult(library_id, profile, images=len(rows), skipped_tables=skipped)
    for row in rows:
        payload, image, media_type, extension = _read_image(root, row, max_bytes)
        asset_id = row.asset_id
        key = f"data/assets/textbooks/{asset_id}/original.{extension}"
        asset = db.get(Asset, asset_id)
        if asset is None:
            db.add(Asset(id=asset_id, storage_key=key, sha256=row.sha256, media_type=media_type))
        elif (asset.storage_key, asset.sha256, asset.media_type) != (key, row.sha256, media_type):
            raise ValueError(f"受管素材记录与清单不一致：{row.path}")
        storage.publish(key, payload)
        db.flush()
        if db.get(TextbookImageEmbedding, (asset_id, profile)) is None:
            db.add(
                TextbookImageEmbedding(
                    asset_id=asset_id,
                    profile=profile,
                    model=embedder.model_id,
                    embedding=checked_vector(embedder.embed_image(image)),
                )
            )
            result.encoded += 1
        else:
            result.reused += 1
        db.merge(
            TextbookImage(
                library_id=library_id,
                source_id=row.id,
                asset_id=asset_id,
                unit=row.unit,
                source_path=row.path,
                pdf_page=row.pdfPage,
                printed_page=row.printedPage,
                markdown_line=row.markdownLine,
                section=row.section,
            )
        )
    stale = delete(TextbookImage).where(
        TextbookImage.library_id == library_id,
        TextbookImage.source_id.not_in([row.id for row in rows]),
    )
    if unit is not None:
        stale = stale.where(TextbookImage.unit == unit)
    result.removed_locations = len(db.scalars(stale.returning(TextbookImage.source_id)).all())
    return result


@dataclass(frozen=True)
class ImageHit:
    asset_id: str
    storage_key: str
    unit: str
    source_path: str
    pdf_page: int
    printed_page: int | None
    score: float


def search_images(
    db: Session, library_id: str, unit: str, query: str, embedder: ImageEmbedder, limit: int = 5
) -> list[ImageHit]:
    query = query.strip()
    if not 1 <= len(query) <= 2000 or not 1 <= limit <= 50:
        raise ValueError("检索文字须为 1 至 2000 个字符，返回条数须为 1 至 50")
    _require_textbook_db(db)
    profile = embedder.profile
    # Repeated occurrences keep their provenance but only appear once in a unit result.
    origins = (
        select(TextbookImage.asset_id, func.min(TextbookImage.source_id).label("source_id"))
        .where(TextbookImage.library_id == library_id, TextbookImage.unit == unit)
        .group_by(TextbookImage.asset_id)
        .subquery()
    )
    candidates = (
        select(TextbookImage, Asset)
        .join(
            origins,
            (origins.c.asset_id == TextbookImage.asset_id)
            & (origins.c.source_id == TextbookImage.source_id),
        )
        .join(Asset, Asset.id == origins.c.asset_id)
        .join(
            TextbookImageEmbedding,
            (TextbookImageEmbedding.asset_id == Asset.id)
            & (TextbookImageEmbedding.profile == profile),
        )
        .where(TextbookImage.library_id == library_id, TextbookImage.unit == unit)
    )
    if db.scalar(select(candidates.exists())) is not True:
        return []
    distance = TextbookImageEmbedding.embedding.cosine_distance(
        checked_vector(embedder.embed_text(query))
    )
    ranked = candidates.add_columns(distance).order_by(distance, Asset.id).limit(limit)
    return [
        ImageHit(
            asset.id,
            asset.storage_key,
            row.unit,
            row.source_path,
            row.pdf_page,
            row.printed_page,
            1.0 - float(value),
        )
        for row, asset, value in db.execute(ranked)
    ]
