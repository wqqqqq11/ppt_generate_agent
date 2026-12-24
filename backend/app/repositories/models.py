from datetime import datetime

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.time import now
from app.repositories.database import Base


class Workspace(Base):
    __tablename__ = "workspace_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)


class Deck(Base):
    __tablename__ = "decks"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    title: Mapped[str] = mapped_column(String(160))
    revision: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Revision(Base):
    __tablename__ = "deck_revisions"
    deck_id: Mapped[str] = mapped_column(ForeignKey("decks.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    document: Mapped[dict] = mapped_column(JSON)
    input_hash: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(160))
    pptx_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    pptx_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Command(Base):
    __tablename__ = "document_commands"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    deck_id: Mapped[str] = mapped_column(ForeignKey("decks.id"))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    payload_hash: Mapped[str] = mapped_column(String(64))
    result_revision: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    __table_args__ = (UniqueConstraint("deck_id", "idempotency_key"),)


class Asset(Base):
    __tablename__ = "assets"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    storage_key: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    media_type: Mapped[str] = mapped_column(String(80))


TEXTBOOK_IMAGE_DIMENSIONS = 1024


class TextbookLibrary(Base):
    __tablename__ = "textbook_libraries"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    library_key: Mapped[str] = mapped_column(String(120))
    title: Mapped[str] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(String(80))
    grade: Mapped[str] = mapped_column(String(80))
    volume: Mapped[str] = mapped_column(String(80))
    publisher: Mapped[str] = mapped_column(Text)
    edition: Mapped[str] = mapped_column(Text)
    source: Mapped[dict] = mapped_column(JSON)
    units: Mapped[dict] = mapped_column(JSON)


class TextbookImage(Base):
    __tablename__ = "textbook_images"
    library_id: Mapped[str] = mapped_column(ForeignKey("textbook_libraries.id"), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id"))
    unit: Mapped[str] = mapped_column(String(24))
    source_path: Mapped[str] = mapped_column(Text)
    pdf_page: Mapped[int] = mapped_column(Integer)
    printed_page: Mapped[int | None] = mapped_column(Integer)
    markdown_line: Mapped[int | None] = mapped_column(Integer)
    section: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (Index("ix_textbook_images_unit", "library_id", "unit"),)


class TextbookImageEmbedding(Base):
    __tablename__ = "textbook_image_embeddings"
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id"), primary_key=True)
    profile: Mapped[str] = mapped_column(String(64), primary_key=True)
    model: Mapped[str] = mapped_column(String(160))
    embedding: Mapped[list[float]] = mapped_column(
        VECTOR(TEXTBOOK_IMAGE_DIMENSIONS).with_variant(JSON(), "sqlite")
    )


class Material(Base):
    __tablename__ = "materials"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24))
    parsed: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class GenerationJob(Base):
    __tablename__ = "generation_jobs"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(80), unique=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    request: Mapped[dict] = mapped_column(JSON)
    template_input: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    native_planning: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    model: Mapped[str] = mapped_column(String(160))
    endpoint: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(24), default="queued")
    stage: Mapped[str] = mapped_column(String(24), default="planning")
    plan: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    deck_id: Mapped[str | None] = mapped_column(ForeignKey("decks.id"), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    report: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    __table_args__ = (Index("ix_generation_pending", "status", "lease_until"),)


class AssetGenerationTask(Base):
    __tablename__ = "asset_generation_tasks"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    service_url: Mapped[str] = mapped_column(String(500))
    request_hash: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    tool_name: Mapped[str] = mapped_column(String(80))
    arguments: Mapped[dict] = mapped_column(JSON)
    submitted_arguments: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    tool_schema: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="prepared")
    remote_job_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    progress: Mapped[dict] = mapped_column(JSON, default=dict)
    timings: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    asset_id: Mapped[str | None] = mapped_column(ForeignKey("assets.id"), nullable=True)
    error: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[str | None] = mapped_column(String(40), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_poll_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    __table_args__ = (UniqueConstraint("service_url", "request_hash", name="uq_asset_service_request"), UniqueConstraint("service_url", "remote_job_id", name="uq_asset_remote_job"), Index("ix_asset_tasks_due", "status", "next_poll_at", "lease_until"))


class GenerationMaterial(Base):
    __tablename__ = "generation_materials"
    job_id: Mapped[str] = mapped_column(ForeignKey("generation_jobs.id"), primary_key=True)
    page_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    slot_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("asset_generation_tasks.id"))
    requirement: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (Index("ix_generation_material_task", "task_id"),)


class NativeTemplate(Base):
    __tablename__ = "native_templates"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(24))
    etag: Mapped[str] = mapped_column(String(64))
    source_key: Mapped[str] = mapped_column(Text)
    source_sha256: Mapped[str] = mapped_column(String(64))
    scan: Mapped[dict] = mapped_column(JSON)
    bindings: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    active_input: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    report: Mapped[dict] = mapped_column(JSON)
    import_attempt: Mapped[int] = mapped_column(Integer, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    __table_args__ = (Index("ix_native_templates_pending", "status", "lease_until"),)
