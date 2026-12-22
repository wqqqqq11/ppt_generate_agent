"""Apply browser commands and publish immutable native PPTX revisions atomically."""

import io
import logging

from lxml import etree as ET
from PIL import Image, ImageOps
from sqlalchemy import select

from app.core.errors import AppError
from app.core.identifiers import digest, fingerprint, new_id
from app.core.storage import LocalStorage
from app.core.time import now
from app.repositories.models import Asset, Command, Revision
from app.schemas.native_template import NativeSlot, NativeTarget, NativeSource
from app.services.courseware.revisions import native_revision, revision_bytes
from app.services.courseware.views import web_view
from app.services.materials.assets import reference_asset
from app.services.pptx.images import image_canvas
from app.services.pptx.layout import bounds
from app.services.pptx.mutations import new_shape, read_image, replace_text, set_frame, write_image
from app.services.pptx.package import Package, encoded, first, objects, rels_name
from app.services.pptx.render import render_native
from app.services.pptx.scan import scan
from app.services.workspace import lock_workspace

logger = logging.getLogger("ppt_agent.native_web")


def _asset_bytes(db, asset_id, settings):
    reference_asset(db, asset_id)
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise AppError(422, "web_asset", "图片素材不存在")
    if asset.media_type not in {"image/png", "image/jpeg", "image/webp"}:
        raise AppError(422, "web_asset_format", "网页换图仅支持 PNG、JPEG 或 WebP")
    try:
        data = LocalStorage(settings.data_root).path(asset.storage_key).read_bytes()
    except OSError as error:
        raise AppError(409, "web_asset_missing", "素材原件缺失，未提交修订") from error
    if digest(data) != asset.sha256:
        raise AppError(409, "web_asset_changed", "图片素材完整性校验失败")
    return data


def save_web(db, settings, deck_id, request):
    lock_workspace(db)
    intent = fingerprint(request.model_dump(mode="json"))
    previous = db.scalar(select(Command).where(Command.deck_id == deck_id, Command.idempotency_key == request.idempotencyKey))
    if previous:
        if previous.payload_hash != intent:
            raise AppError(409, "idempotency_conflict", "同一保存请求不能携带不同编辑内容")
        return native_revision(db, deck_id, previous.result_revision)[2]
    deck, row, document = native_revision(db, deck_id)
    if deck.revision != request.baseRevision:
        raise AppError(409, "revision_conflict", "课件已有新修订，请保留当前输入并重新载入")
    view = web_view(row, settings)
    package = Package(revision_bytes(row, settings), settings)
    original_parts = dict(package.parts)
    scanned = scan(revision_bytes(row, settings), settings)
    roots = {sid: (part, root) for sid, _, part, root in package.slides()}
    records = {(page["id"], obj["id"]): obj for page in view["pages"] for obj in page["objects"]}
    observed = {(slide["slideId"], obj["id"]): obj for slide in scanned["slides"] for obj in slide["objects"]}
    aliases, images = {}, {}
    edited_targets = set()
    for operation in request.operations:
        if operation.pageId not in roots:
            raise AppError(422, "web_page_missing", "编辑目标幻灯片不存在")
        part, root = roots[operation.pageId]
        key = (operation.pageId, operation.objectId)
        object_id = aliases.get(key, operation.objectId)
        by_id = objects(root)
        if operation.op == "insert":
            if key in records or key in aliases:
                raise AppError(422, "web_object_duplicate", "新增对象标识重复")
            object_id = str(max((int(value) for value in by_id), default=1) + 1)
            shape = new_shape(first(root, "./p:cSld/p:spTree"), object_id, operation.kind, scanned["widthEmu"])
            aliases[key] = object_id
            records[key] = {"kind": operation.kind, "canEditText": operation.kind == "text", "canTransform": True, "canDelete": True}
            set_frame(shape, operation.frame, scanned["widthEmu"], scanned["heightEmu"])
            if operation.kind == "image":
                images[key] = [_asset_bytes(db, operation.assetId, settings), {"x": 0, "y": 0, "w": 1, "h": 1}]
        else:
            shape = by_id.get(object_id)
            if shape is None or key not in records:
                raise AppError(422, "web_object_unsupported", "编辑目标不存在或不是可安全编辑的独立对象")
        record = records[key]
        edited_targets.add((operation.pageId, object_id))
        if operation.op == "text" or operation.op == "insert" and operation.kind == "text":
            if record["kind"] != "text" or not record["canEditText"]:
                raise AppError(422, "web_text_unsupported", "此对象的文字格式或动画范围不能安全改写")
            paragraphs = operation.text.split("\n")
            if len(paragraphs) > 30:
                raise AppError(422, "web_text_paragraphs", "单个文本框最多保存 30 个段落，请拆分文本框")
            source = observed.get(key)
            if source and any(a["scope"] != "object" for a in source["animations"]) and len(paragraphs) != len(source["paragraphs"]):
                raise AppError(422, "web_animation_range", "此文字有段落动画，修改时必须保留原段落数量")
            target = NativeTarget(objectId=object_id, objectSha256=digest(ET.tostring(shape, method="c14n")))
            slot = NativeSlot(id="web_text", name="网页文字", purpose="网页文字", target=target, kind="text", sources=[NativeSource(field="content")], allowParagraphChange=not source or all(a["scope"] == "object" for a in source["animations"]))
            replace_text(shape, slot, paragraphs)
        elif operation.op == "frame":
            if not record["canTransform"]:
                raise AppError(422, "web_frame_unsupported", "此对象的形状外观保留在原生背景中，暂不支持移动和缩放")
            if record["kind"] == "image" and key not in images:
                images[key] = list(read_image(package, part, shape))
            set_frame(shape, operation.frame, scanned["widthEmu"], scanned["heightEmu"])
        elif operation.op in {"image", "crop"}:
            if record["kind"] != "image":
                raise AppError(422, "web_image_type", "只有图片对象可以换图或裁剪")
            if key not in images:
                images[key] = list(read_image(package, part, shape))
            if operation.op == "image":
                images[key] = [_asset_bytes(db, operation.assetId, settings), {"x": 0, "y": 0, "w": 1, "h": 1}]
            else:
                images[key][1] = operation.crop.model_dump()
        elif operation.op == "delete":
            if not record["canDelete"]:
                raise AppError(422, "web_animation_target", "此对象被原生动画引用，不能直接删除")
            shape.getparent().remove(shape)
            records.pop(key)
            images.pop(key, None)
    for (page_id, client_id), (data, crop) in images.items():
        part, root = roots[page_id]
        shape = objects(root)[aliases.get((page_id, client_id), client_id)]
        with Image.open(io.BytesIO(data)) as image:
            if image.width * image.height > 24_000_000:
                raise AppError(422, "web_image_size", "图片像素超过编辑上限")
            image = ImageOps.exif_transpose(image).convert("RGBA")
            left, top = min(image.width - 1, round(crop["x"] * image.width)), min(image.height - 1, round(crop["y"] * image.height))
            right, bottom = max(left + 1, min(image.width, round((crop["x"] + crop["w"]) * image.width))), max(top + 1, min(image.height, round((crop["y"] + crop["h"]) * image.height)))
            cropped = image.crop((left, top, right, bottom))
            buffer = io.BytesIO()
            cropped.save(buffer, "PNG")
        ext = first(shape, "./p:spPr/a:xfrm/a:ext")
        frame = {"w": int(ext.get("cx")), "h": int(ext.get("cy"))}
        canvas, _ = image_canvas(buffer.getvalue(), frame, "contain", trim=False, inset_ratio=0)
        write_image(package, part, shape, canvas)
    for part, root in roots.values():
        package.parts[part] = encoded(root)
    preserved = {}
    for page_id, (part, root) in roots.items():
        original = objects(ET.fromstring(original_parts[part]))
        final = objects(root)
        for object_id, shape in original.items():
            if (page_id, object_id) not in edited_targets:
                before = digest(ET.tostring(shape, method="c14n"))
                after = digest(ET.tostring(final[object_id], method="c14n")) if object_id in final else None
                if before != after:
                    raise AppError(500, "web_preservation", "未编辑对象发生变化，未提交修订", pageId=page_id, objectId=object_id)
                preserved[f"{page_id}/{object_id}"] = before
        original_root = ET.fromstring(original_parts[part])
        for tag in ("timing", "transition"):
            before, after = first(original_root, "./p:" + tag), first(root, "./p:" + tag)
            if (ET.tostring(before) if before is not None else None) != (ET.tostring(after) if after is not None else None):
                raise AppError(500, "web_animation_preservation", "原生动画或切换发生非预期变化，未提交修订", pageId=page_id)
    payload = package.bytes()
    final_scan = scan(payload, settings)
    mutable = {part for part, _ in roots.values()} | {rels_name(part) for part, _ in roots.values()} | {"[Content_Types].xml"}
    for part, data in original_parts.items():
        if part not in mutable and package.parts.get(part) != data:
            raise AppError(500, "web_preservation", "未编辑的共享资源发生变化，未提交修订", part=part)
    layout = []
    for slide in final_scan["slides"]:
        regions, separators = [], []
        for obj in slide["objects"]:
            frame = obj["frame"]
            if not frame or obj["grouped"] or obj["hidden"] or frame["rotation"]:
                continue
            matching = next((key for key in records if key[0] == slide["slideId"] and aliases.get(key, key[1]) == obj["id"]), None)
            kind = records[matching]["kind"] if matching is not None else None
            if kind == "text" and obj["text"].strip():
                regions.append({"slotId": obj["id"], "objectId": obj["id"], "name": obj["name"], "purpose": obj["name"], "kind": "text", "boundsPt": bounds(frame), "texts": obj["paragraphs"]})
            elif kind == "image" and matching in images:
                regions.append({"slotId": obj["id"], "objectId": obj["id"], "name": obj["name"], "purpose": obj["name"], "kind": "image", "boundsPt": bounds(frame), "texts": []})
            elif not obj["text"].strip() and 0 <= frame["h"] <= 3 * 12700 and frame["w"] >= 24 * 12700:
                separators.append({"objectId": obj["id"], "name": obj["name"], "boundsPt": bounds(frame)})
        layout.append({"widthPt": final_scan["widthEmu"] / 12700, "heightPt": final_scan["heightEmu"] / 12700, "regions": regions, "separators": separators})
    # Real PPTX rendering is the publication gate. The browser canvas is an
    # editing aid and is never used to reconstruct the downloadable document.
    render = render_native(payload, settings, len(final_scan["slides"]), layout_pages=layout)
    sha = digest(payload)
    key = f"data/native-decks/{deck_id}/objects/{sha}/deck.pptx"
    LocalStorage(settings.data_root).publish(key, payload)
    updated = document.model_copy(deep=True)
    updated.revision, updated.pptxSha256, updated.render = deck.revision + 1, sha, render
    updated.semanticStatus = "stale-after-edit"
    updated.metadata = {**updated.metadata, "webEdit": {"baseRevision": request.baseRevision, "operationHash": intent, "unchangedObjectSha256": preserved, "animations": "native-timing-and-transitions-preserved"}, "readback": [{"slideId": slide["slideId"], "texts": [{"objectId": obj["id"], "text": obj["text"]} for obj in slide["objects"] if obj["kind"] == "text"]} for slide in final_scan["slides"]]}
    raw = updated.model_dump(mode="json")
    db.add(Revision(deck_id=deck_id, revision=updated.revision, document=raw, input_hash=fingerprint(raw), reason="网页编辑课件", pptx_key=key, pptx_sha256=sha))
    db.add(Command(id=new_id(), deck_id=deck_id, idempotency_key=request.idempotencyKey, payload_hash=intent, result_revision=updated.revision, payload=request.model_dump(mode="json")))
    deck.revision, deck.updated_at = updated.revision, now()
    db.commit()
    logger.info("native_web_saved deck_id=%s revision=%s operations=%s", deck_id, updated.revision, len(request.operations))
    return updated
