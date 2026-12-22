"""Read and verify immutable native PPTX revisions."""

from app.core.errors import AppError
from app.core.storage import LocalStorage
from app.repositories.models import Revision
from app.schemas.native_template import NativeDeck
from app.services.workspace import get_deck
from app.core.identifiers import digest


def native_revision(db, deck_id, revision=None):
    deck = get_deck(db, deck_id)
    row = db.get(Revision, (deck_id, revision or deck.revision))
    if row is None:
        raise AppError(404, "revision_missing", "修订不存在")
    if not row.pptx_key or row.document.get("schemaVersion") != "native-pptx/1":
        raise AppError(409, "native_revision_required", "此课件没有原生 PPTX 修订，请重新生成")
    return deck, row, NativeDeck.model_validate(row.document)


def revision_bytes(row, settings):
    path = LocalStorage(settings.data_root).path(row.pptx_key)
    if not path.is_file() or digest(path.read_bytes()) != row.pptx_sha256:
        raise AppError(409, "native_revision_corrupt", "原生修订文件缺失或指纹不一致，未改写任何修订")
    return path.read_bytes()
