import hashlib
import json
import uuid
from typing import Any, cast

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.settings import Settings
from app.core.storage import LocalStorage
from app.core.time import now
from app.repositories.models import Asset, Command, Deck, Revision, Workspace
from app.schemas.document import CommandRequest, Doc
from app.services.definitions import get_catalog, validate_document_template


def new_id() -> str:
    return uuid.uuid4().hex


def fingerprint(value: dict) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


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


def read_document(db: Session, deck_id: str, revision: int | None = None) -> Doc:
    deck = get_deck(db, deck_id)
    saved = db.get(Revision, (deck_id, revision or deck.revision))
    if saved is None:
        raise AppError(404, "revision_not_found", "该修订不存在")
    if saved.document.get("schemaVersion") != "0.4.0":
        raise AppError(409, "document_schema_unsupported", "该课件使用已停用的文档结构，请新建课件")
    return Doc.model_validate(saved.document)


def current_deck_count(db: Session) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(Deck)
            .join(Revision, (Revision.deck_id == Deck.id) & (Revision.revision == Deck.revision))
            .where(Revision.document["schemaVersion"].as_string() == "0.4.0")
        )
        or 0
    )


def create_sample(db: Session, key: str, storage: LocalStorage, settings: Settings) -> Doc:
    from app.services.sample import make_sample

    lock_workspace(db)
    sample_hash = fingerprint({"sample": "pythagoras-v1"})
    previous = db.scalar(
        select(Command)
        .where(
            Command.idempotency_key.in_([f"create:{key}", f"create_{key}"]),
            Command.payload_hash == sample_hash,
        )
        .order_by(Command.created_at, Command.id)
        .limit(1)
    )
    if previous:
        return read_document(db, previous.deck_id, previous.result_revision)
    if current_deck_count(db) >= settings.max_decks:
        raise AppError(429, "deck_quota", "课件数量已达当前工作空间上限")
    doc, image = make_sample()
    asset = doc.assets[0]
    storage_key = f"data/assets/workspace/{asset.id}/original.svg"
    storage.publish(storage_key, image)
    db.add(
        Asset(
            id=asset.id,
            storage_key=storage_key,
            sha256=asset.sha256,
            media_type="image/svg+xml",
        )
    )
    db.add(Deck(id=doc.docId, title=doc.title, revision=1))
    db.flush()
    payload = doc.model_dump(mode="json")
    db.add(
        Revision(
            deck_id=doc.docId,
            revision=1,
            document=payload,
            input_hash=fingerprint(payload),
            reason="创建教学样本",
        )
    )
    db.add(
        Command(
            id=new_id(),
            deck_id=doc.docId,
            idempotency_key=f"create:{key}",
            payload_hash=sample_hash,
            result_revision=1,
            payload={"op": "createSample"},
        )
    )
    db.commit()
    return doc


def commit_command(
    db: Session, deck_id: str, request: CommandRequest, settings: Settings | None = None
) -> Doc:
    deck = get_deck(db, deck_id)
    body = request.model_dump(mode="json")
    digest = fingerprint(body)
    previous = db.scalar(
        select(Command).where(
            Command.deck_id == deck_id, Command.idempotency_key == request.idempotencyKey
        )
    )
    if previous:
        if previous.payload_hash != digest:
            raise AppError(409, "idempotency_conflict", "同一个请求标识不能用于不同修改")
        return read_document(db, deck_id, previous.result_revision)
    if deck.revision != request.baseRevision:
        raise AppError(
            409,
            "revision_conflict",
            "课件已被更新，请保留当前输入并重新载入最新版本",
            latestRevision=deck.revision,
        )
    data = read_document(db, deck_id).model_dump(mode="json")
    if any(o.op == "restoreRevision" for o in request.operations) and len(request.operations) != 1:
        raise AppError(422, "invalid_command", "恢复修订必须单独提交")
    for operation in request.operations:
        element: dict[str, Any] = {}
        if hasattr(operation, "elementId"):
            found = next(
                (e for p in data["pages"] for e in p["elements"] if e["id"] == operation.elementId),
                None,
            )
            if found is None:
                raise AppError(422, "invalid_element", "元素不存在")
            element = found
            if element["locked"] and operation.op != "setElementProtection":
                raise AppError(409, "element_locked", "该元素已锁定，请先解锁")

        def protect(field, target=element):
            target["lastEditedBy"] = "user"
            target["aiProtectedFields"] = list(
                dict.fromkeys([*target.get("aiProtectedFields", []), field])
            )

        match operation.op:
            case "replaceText":
                if element["type"] != "text":
                    raise AppError(422, "invalid_element", "只能编辑存在的文本元素")
                if element["locked"]:
                    raise AppError(409, "element_locked", "该元素已锁定")
                element["blocks"] = [b.model_dump() for b in operation.blocks]
                element["lastEditedBy"] = "user"
                protect("content")
                if element["role"] == "title":
                    title = " ".join(
                        "".join(r["text"] for r in b["runs"]) for b in element["blocks"]
                    ).strip()
                    if not title or len(title) > 160:
                        raise AppError(422, "invalid_page_title", "页面标题长度必须为 1–160 个字符")
                    page = next(p for p in data["pages"] if element in p["elements"])
                    page["title"] = title
                    next(p for p in data["contentPlan"]["pages"] if p["id"] == page["id"])[
                        "title"
                    ] = title
                for citation in data["citations"]:
                    if citation["elementId"] == element["id"]:
                        citation["status"] = "needs-review"
                        citation["blockId"] = None
            case "setFrameOverride":
                if operation.frame is None and element["slotId"] is None:
                    raise AppError(422, "invalid_frame", "自由元素没有模板位置可恢复")
                element["frameOverride"] = operation.frame.model_dump() if operation.frame else None
                protect("geometry")
            case "setVisualOverride":
                element["visualOverride"] = (
                    operation.visual.model_dump() if operation.visual else None
                )
                protect("appearance")
            case "setImageCrop":
                if element["type"] != "image":
                    raise AppError(422, "invalid_element", "只能裁剪图片")
                element["crop"] = operation.crop.model_dump() if operation.crop else None
                protect("crop")
            case "setElementProtection":
                element["locked"] = operation.locked
                element["lastEditedBy"] = "user"
            case "replaceImage":
                if element["type"] != "image" or settings is None:
                    raise AppError(422, "invalid_element", "只能替换图片对象")
                from app.services.asset_library import reference_asset

                ref = reference_asset(db, operation.assetId)
                if ref["id"] not in {a["id"] for a in data["assets"]}:
                    data["assets"].append(ref)
                element.update(assetId=ref["id"], crop=None)
                element["alt"] = "教学图片"
                protect("asset")
                protect("crop")
            case "insertElement":
                page = next((p for p in data["pages"] if p["id"] == operation.pageId), None)
                added = operation.element.model_dump(mode="json")
                if page is None or added["role"] == "title" or added["slotId"] is not None:
                    raise AppError(422, "invalid_element", "新增对象应为有独立位置的非标题元素")
                if added["type"] not in {"text", "image"}:
                    raise AppError(422, "invalid_element", "当前支持新增文字与图片")
                if added["type"] == "image":
                    if settings is None:
                        raise AppError(422, "asset_missing", "缺少素材上下文")
                    from app.services.asset_library import reference_asset

                    ref = reference_asset(db, added["assetId"])
                    if ref["id"] not in {a["id"] for a in data["assets"]}:
                        data["assets"].append(ref)
                added.update(
                    origin="manual",
                    lastEditedBy="user",
                    citationIds=[],
                    aiProtectedFields=["content", "geometry"],
                )
                page["elements"].append(added)
            case "deleteElement":
                if element["role"] == "title":
                    raise AppError(422, "invalid_element", "页面标题请通过修改文字调整")
                page = next(p for p in data["pages"] if element in p["elements"])
                page["elements"].remove(element)
                data["citations"] = [
                    c for c in data["citations"] if c["elementId"] != operation.elementId
                ]
            case "reorderElements":
                page = next((p for p in data["pages"] if p["id"] == operation.pageId), None)
                if (
                    page is None
                    or len(operation.elementIds) != len(page["elements"])
                    or set(operation.elementIds) != {e["id"] for e in page["elements"]}
                ):
                    raise AppError(422, "invalid_order", "层级顺序必须完整且不重复")
                if any(
                    e["locked"] and operation.elementIds.index(e["id"]) != i
                    for i, e in enumerate(page["elements"])
                ):
                    raise AppError(409, "element_locked", "调整层级前请先解锁相关对象")
                mapping = {e["id"]: e for e in page["elements"]}
                page["elements"] = [mapping[i] for i in operation.elementIds]
            case "setNotes":
                page = next((p for p in data["pages"] if p["id"] == operation.pageId), None)
                if page is None:
                    raise AppError(422, "invalid_page", "页面不存在")
                page["notes"] = operation.notes
            case "renameDeck":
                if not operation.title.strip():
                    raise AppError(422, "invalid_title", "课件名称不能为空")
                data["title"] = operation.title.strip()
            case "restoreRevision":
                data = read_document(db, deck_id, operation.revision).model_dump(mode="json")
    data["revision"] = request.baseRevision + 1
    used_assets = {
        e["assetId"] for p in data["pages"] for e in p["elements"] if e["type"] == "image"
    }
    data["assets"] = [ref for ref in data["assets"] if ref["id"] in used_assets]
    data["schemaVersion"] = "0.4.0"
    for page in data["pages"]:
        page["timeline"] = None
    try:
        validated = Doc.model_validate(data)
    except ValidationError:
        raise AppError(422, "document_invalid", "修改违反文档结构或引用规则，请检查内容") from None
    from app.services.timelines import resolve_timelines

    catalog = get_catalog(validated.spec.templateId)
    validated = resolve_timelines(validated, catalog)
    validate_document_template(validated, catalog)
    # Compare-and-swap protects PostgreSQL and SQLite, independently of in-memory reads.
    changed = db.execute(
        update(Deck)
        .where(Deck.id == deck_id, Deck.revision == request.baseRevision)
        .values(revision=validated.revision, title=validated.title, updated_at=now())
    )
    if cast(CursorResult, changed).rowcount != 1:
        db.rollback()
        # A concurrent identical request may already have committed; let callers safely replay.
        previous = db.scalar(
            select(Command).where(
                Command.deck_id == deck_id, Command.idempotency_key == request.idempotencyKey
            )
        )
        if previous and previous.payload_hash == digest:
            return read_document(db, deck_id, previous.result_revision)
        raise AppError(409, "revision_conflict", "课件已被更新，当前输入尚未覆盖服务器版本")
    db.add(
        Revision(
            deck_id=deck_id,
            revision=validated.revision,
            document=validated.model_dump(mode="json"),
            input_hash=fingerprint(validated.model_dump(mode="json")),
            reason=request.reason,
        )
    )
    db.add(
        Command(
            id=new_id(),
            deck_id=deck_id,
            idempotency_key=request.idempotencyKey,
            payload_hash=digest,
            result_revision=validated.revision,
            payload=body,
        )
    )
    db.commit()
    return validated
