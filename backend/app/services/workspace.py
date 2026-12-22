"""Workspace locking and native courseware quota queries."""

from typing import cast

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.repositories.models import Deck, Revision, Workspace


def lock_workspace(db: Session) -> None:
    # Serialize quota and idempotency checks on both PostgreSQL and local SQLite.
    locked = db.execute(update(Workspace).where(Workspace.id == 1).values(id=1))
    if cast(CursorResult, locked).rowcount != 1:
        raise AppError(503, "workspace_unavailable", "工作空间数据库尚未就绪")


def get_deck(db: Session, deck_id: str) -> Deck:
    deck = db.get(Deck, deck_id)
    if deck is None:
        raise AppError(404, "not_found", "课件不存在")
    return deck


def current_deck_count(db: Session) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(Deck)
            .join(Revision, (Revision.deck_id == Deck.id) & (Revision.revision == Deck.revision))
            .where(Revision.document["schemaVersion"].as_string() == "native-pptx/1")
        )
        or 0
    )
