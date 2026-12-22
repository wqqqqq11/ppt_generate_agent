"""Shared workspace summaries and immutable revision history."""

from app.schemas.common import Model


class DeckSummary(Model):
    id: str
    title: str
    revision: int
    subject: str
    grade: str
    pageCount: int
    updatedAt: str


class HistoryEntry(Model):
    revision: int
    reason: str
    createdAt: str


