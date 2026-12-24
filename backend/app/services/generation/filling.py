"""Fill ordered slide copies and verify native resource/animation preservation."""

import copy
import io
import posixpath

from lxml import etree as ET
from PIL import Image

from app.core.errors import AppError
from app.core.identifiers import digest, new_id
from app.core.storage import LocalStorage
from app.services.generation.regions import blueprint_text_formatting, native_page_layout, validate_native_page
from app.services.pptx.images import image_canvas
from app.services.pptx.media import replace_embedded_media, verify_embedded_media
from app.services.pptx.mutations import replace_text, write_bound_picture
from app.services.pptx.package import NS, Package, encoded, first, objects, rels_name, resolve, xml, xpath
from app.services.templates.diagnostics import log_template_failure


def replace_picture(package, slide_part, shape, slot, prepared, db, settings, frame=None):
    from app.repositories.models import Asset

    presentation = None
    if prepared is None:
        buffer = io.BytesIO()
        Image.new("RGBA", (1, 1), (0, 0, 0, 0)).save(buffer, "PNG")
        payload = buffer.getvalue()
    else:
        if not {"display", "export"}.issubset(prepared.asset.allowedUses):
            raise AppError(422, "native_asset_use", "教材图片不允许显示或导出")
        asset = db.get(Asset, prepared.asset.id)
        if asset is None or asset.sha256 != prepared.asset.sha256:
            raise AppError(409, "native_asset_missing", "教材图片登记与快照不一致")
        path = LocalStorage(settings.data_root).path(asset.storage_key)
        if not path.is_file() or digest(path.read_bytes()) != asset.sha256:
            raise AppError(409, "native_asset_hash", "教材图片原件缺失或指纹不一致")
        payload, presentation = image_canvas(path.read_bytes(), frame, slot.imageFit, trim=slot.imageTrim)
    record = write_bound_picture(package, slide_part, shape, slot.operation, payload, frame=frame, description=prepared.visual.subject if prepared is not None else "")
    return {"objectId": slot.target.objectId, "operation": slot.operation, "assetId": prepared.asset.id if prepared else None, "mediaPart": record["mediaPart"], "mediaSha256": record["mediaSha256"], "relationshipId": record["relationshipId"], "presentation": presentation}


def fill_native(pptx, bindings, scanned, draft, blueprints, db, settings, *, preview_image_labels=None):
    if preview_image_labels is not None and len(preview_image_labels) != len(blueprints):
        raise AppError(422, "native_preview_sources", "排版预览的图片标签页数不一致")
    if any(getattr(blueprint, "pendingMedia", []) for blueprint in blueprints):
        raise AppError(409, "native_materials_pending", "素材需求尚未取得实际产物，不能发布课件")
    missing_media = [{"pageId": blueprint.pageId if hasattr(blueprint, "pageId") else None, "slotId": slot.id, "objectId": slot.target.objectId} for blueprint in blueprints for slot in blueprint.prototype.slots if slot.kind in {"audio", "video"} and not any(item.slotId == slot.id for item in getattr(blueprint, "mediaAssets", []))]
    if missing_media:
        raise AppError(409, "native_materials_pending", "音视频区域尚未绑定真实素材，不能发布模板示例", missingMedia=missing_media)
    package = Package(pptx, settings)
    originals = {sid: (part, root) for sid, _, part, root in package.slides()}
    presentation_rels = package.relationships("ppt/presentation.xml")
    presentation_refs = {
        value for node in package.presentation.iter() for key, value in node.attrib.items()
        if key.startswith(f"{{{NS['r']}}}")
    }
    for rel in list(presentation_rels):
        # Some exporters add unused presentation-level notes relationships.
        # Their notes-to-slide backlinks keep original slides reachable after
        # pruning. Generated slides handle their own notes below.
        unused_notes = rel.get("Type", "").endswith("/notesSlide") and rel.get("Id") not in presentation_refs
        if rel.get("Type", "").endswith("/slide") or unused_notes:
            presentation_rels.remove(rel)
    slide_list = first(package.presentation, "./p:sldIdLst")
    for item in list(slide_list):
        slide_list.remove(item)
    # Custom shows and section ranges reference the template sequence, not generated copies.
    if xpath(package.presentation, "./p:custShowLst | ./p:extLst//*[local-name()='sectionLst']"):
        raise AppError(422, "native_sequence_unsupported", "模板包含自定义放映或分节引用，请在源文件中处理后导入")
    mappings, expected_texts, image_manifest, layout_pages = [], [], [], []
    media_manifest = []
    untouched = {}
    for index, (page, blueprint) in enumerate(zip(draft.pages, blueprints, strict=True)):
        prototype = blueprint.prototype
        try:
            values = validate_native_page(page, blueprint, scanned, preview_image_labels=preview_image_labels[index] if preview_image_labels is not None else None)
        except AppError as error:
            error.details.update(pageNumber=prototype.pageNumber, outputPageNumber=index + 1)
            log_template_failure(bindings.templateId, "filling", None, {"code": error.code, "message": error.message, "details": error.details}, scanned)
            raise
        original_part, original_root = originals[prototype.slideId]
        root = copy.deepcopy(original_root)
        root.set("show", "1")
        part = f"ppt/slides/native-{new_id()}.xml"
        rels = package.relationships(original_part)
        for rel in list(rels):
            if rel.get("TargetMode") == "External":
                continue
            linked = resolve(original_part, rel.get("Target"))
            if rel.get("Type", "").endswith(("/comments", "/commentAuthors")) or rel.get("Type", "").endswith("/notesSlide") and prototype.notes == "clear":
                rels.remove(rel)
            elif rel.get("Type", "").endswith("/notesSlide"):
                notes_part = f"ppt/notesSlides/native-{new_id()}.xml"
                package.parts[notes_part] = package.parts[linked]
                notes_rels = package.relationships(linked)
                for nr in notes_rels:
                    destination = part if nr.get("Type", "").endswith("/slide") else resolve(linked, nr.get("Target"))
                    nr.set("Target", posixpath.relpath(destination, posixpath.dirname(notes_part)))
                package.parts[rels_name(notes_part)] = encoded(notes_rels)
                rel.set("Target", posixpath.relpath(notes_part, posixpath.dirname(part)))
                types = xml(package.parts["[Content_Types].xml"])
                ET.SubElement(types, f"{{{NS['ct']}}}Override", PartName="/" + notes_part, ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml")
                package.parts["[Content_Types].xml"] = encoded(types)
            else:
                rel.set("Target", posixpath.relpath(linked, posixpath.dirname(part)))
        package.parts[rels_name(part)] = encoded(rels)
        by_id = objects(root)
        scan_slide = next(s for s in scanned["slides"] if s["slideId"] == prototype.slideId)
        observed = {obj["id"]: obj for obj in scan_slide["objects"]}
        changed = set()
        expected = []
        formatting = {item.slotId: item for item in blueprint_text_formatting(blueprint)}
        for slot in prototype.slots:
            shape = by_id[slot.target.objectId]
            if slot.kind == "text":
                try:
                    replace_text(shape, slot, values[slot.id], formatting=formatting.get(slot.id))
                except AppError as error:
                    error.details.update(pageNumber=prototype.pageNumber, pageIndex=index, outputPageNumber=index + 1, objectId=slot.target.objectId, objectName=slot.name, slotId=slot.id)
                    log_template_failure(bindings.templateId, "filling", None, {"code": error.code, "message": error.message, "details": error.details}, scanned)
                    raise
                expected.extend(values[slot.id])
            elif slot.kind in {"audio", "video"}:
                prepared = next((item for item in blueprint.mediaAssets if item.slotId == slot.id), None)
                try:
                    record = replace_embedded_media(package, part, root, shape, slot, prepared, db, settings)
                except AppError as error:
                    error.details.update(pageIndex=index, pageNumber=prototype.pageNumber, outputPageNumber=index + 1, objectId=slot.target.objectId, slotId=slot.id)
                    log_template_failure(bindings.templateId, "media-filling", None, {"code": error.code, "message": error.message, "details": error.details}, scanned)
                    raise
                media_manifest.append({"pageId": blueprint.pageId, "slidePart": part, **record})
            else:
                try:
                    record = replace_picture(package, part, shape, slot, values[slot.id][0] if values[slot.id] else None, db, settings, observed[slot.target.objectId]["frame"])
                except AppError as error:
                    error.details.update(pageIndex=blueprint.pageIndex, pageNumber=prototype.pageNumber, outputPageNumber=index + 1, objectId=slot.target.objectId, objectName=slot.name, slotId=slot.id)
                    log_template_failure(bindings.templateId, "filling", None, {"code": error.code, "message": error.message, "details": error.details}, scanned)
                    raise
                if first(shape, "./p:blipFill/a:blip | ./p:spPr/a:blipFill/a:blip").get(f"{{{NS['r']}}}embed") != record["relationshipId"] or digest(package.parts[record["mediaPart"]]) != record["mediaSha256"]:
                    raise AppError(500, "native_image_write", "教材图片未正确写入原生对象及独立资源关系", pageIndex=index, slotId=slot.id)
                image_manifest.append({"pageId": blueprint.pageId, "slidePart": part, "slotId": slot.id, **record})
            changed.add(slot.target.objectId)
        for rule in prototype.objects:
            if rule.action == "clear":
                replace_text(by_id[rule.target.objectId], None, [])
                changed.add(rule.target.objectId)
        for obj in scan_slide["objects"]:
            if obj["hidden"] and prototype.hiddenContent == "clear":
                replace_text(by_id[obj["id"]], None, [])
                changed.add(obj["id"])
        original_objects = objects(original_root)
        for object_id in by_id.keys() - changed:
            before = digest(ET.tostring(original_objects[object_id], method="c14n"))
            after = digest(ET.tostring(by_id[object_id], method="c14n"))
            if before != after:
                raise AppError(500, "native_preservation_failed", "未填充对象发生变化，拒绝发布")
            untouched[f"{index + 1}/{object_id}"] = before
        for tag in ("timing", "transition"):
            before, after = first(original_root, "./p:" + tag), first(root, "./p:" + tag)
            if (ET.tostring(before) if before is not None else None) != (ET.tostring(after) if after is not None else None):
                raise AppError(500, "native_animation_changed", "原生动画或切换发生非预期变化")
        package.parts[part] = encoded(root)
        rid = "rIdNative" + new_id()
        ET.SubElement(presentation_rels, f"{{{NS['rel']}}}Relationship", Id=rid, Type=NS["r"] + "/slide", Target=posixpath.relpath(part, "ppt"))
        slide_id = str(256 + index)
        node = ET.SubElement(slide_list, f"{{{NS['p']}}}sldId", id=slide_id)
        node.set(f"{{{NS['r']}}}id", rid)
        types = xml(package.parts["[Content_Types].xml"])
        ET.SubElement(types, f"{{{NS['ct']}}}Override", PartName="/" + part, ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml")
        package.parts["[Content_Types].xml"] = encoded(types)
        mappings.append({"pageId": blueprint.pageId, "prototypeId": prototype.id, "sourceSlideId": prototype.slideId, "slideId": slide_id, "objects": {key: key for key in by_id}, "slots": {slot.id: slot.target.model_dump(exclude_none=True) for slot in prototype.slots}})
        expected_texts.append(expected)
        layout_pages.append(native_page_layout(prototype, scanned, values, [record for record in image_manifest if record["pageId"] == blueprint.pageId]))
    package.parts["ppt/presentation.xml"] = encoded(package.presentation)
    package.parts[rels_name("ppt/presentation.xml")] = encoded(presentation_rels)
    root_rels = xml(package.parts["_rels/.rels"])
    for rel in list(root_rels):
        if rel.get("Type", "").endswith("/thumbnail"):
            root_rels.remove(rel)
    package.parts["_rels/.rels"] = encoded(root_rels)
    if "docProps/app.xml" in package.parts:
        properties = xml(package.parts["docProps/app.xml"])
        for node in list(properties):
            if ET.QName(node).localname == "Slides":
                node.text = str(len(blueprints))
            elif ET.QName(node).localname == "HiddenSlides":
                node.text = "0"
            elif ET.QName(node).localname in {"HeadingPairs", "TitlesOfParts"}:
                properties.remove(node)
        package.parts["docProps/app.xml"] = encoded(properties)
    result = package.bytes(prune=True)
    preserved_parts = {}
    original_package = Package(pptx, settings)
    mutable_parts = {"[Content_Types].xml", "ppt/presentation.xml", rels_name("ppt/presentation.xml"), "_rels/.rels", "docProps/app.xml"}
    for name in (original_package.parts.keys() & package.parts.keys()) - mutable_parts:
        if original_package.parts[name] != package.parts[name]:
            raise AppError(500, "native_part_changed", "共享原生资源发生非预期修改", part=name)
        preserved_parts[name] = digest(package.parts[name])
    retained = {slide["part"]: slide["pageNumber"] for slide in scanned["slides"] if slide["part"] in package.parts}
    if retained:
        issues = []
        for name in sorted(package.parts):
            if not name.endswith(".rels"):
                continue
            owner = "" if name == "_rels/.rels" else name.replace("/_rels/", "/")[:-5]
            for rel in xml(package.parts[name]):
                if rel.get("TargetMode") == "External":
                    continue
                target = resolve(owner, rel.get("Target", ""))
                if target in retained:
                    issues.append({"code": "native_unused_slide", "pageNumber": retained[target], "part": target, "message": f"模板原页仍被 {owner or '_rels/.rels'} 的关系 {rel.get('Id')} 引用"})
        failure = {"code": "native_unused_slide", "message": "未使用的模板原页仍被引用，拒绝发布", "issues": issues}
        log_template_failure(bindings.templateId, "filling", None, failure, scanned)
        raise AppError(500, failure["code"], failure["message"], issues=issues)
    final_package = Package(result, settings)
    if sum(len(blueprint.materials) for blueprint in blueprints) != sum(record["assetId"] is not None for record in image_manifest):
        raise AppError(500, "native_image_write", "原生文件图片数量与已绑定教学素材不一致")
    final_objects = {}
    for record in image_manifest:
        if record["slidePart"] not in final_objects:
            final_objects[record["slidePart"]] = objects(final_package.root(record["slidePart"]))
        target = final_objects[record["slidePart"]].get(record["objectId"])
        blip = first(target, "./p:blipFill/a:blip | ./p:spPr/a:blipFill/a:blip") if target is not None else None
        relationships = final_package.relationships(record["slidePart"])
        relationship = next((item for item in relationships if item.get("Id") == record["relationshipId"]), None)
        if (
            blip is None or blip.get(f"{{{NS['r']}}}embed") != record["relationshipId"]
            or relationship is None or relationship.get("TargetMode") == "External"
            or not relationship.get("Type", "").endswith("/image")
            or resolve(record["slidePart"], relationship.get("Target")) != record["mediaPart"]
            or digest(final_package.parts.get(record["mediaPart"], b"")) != record["mediaSha256"]
        ):
            raise AppError(500, "native_image_write", "图片资源未完整保留在最终 PPTX 文件中", pageId=record["pageId"], slotId=record["slotId"])
    if sum(len(getattr(blueprint, "mediaAssets", [])) for blueprint in blueprints) != len(media_manifest):
        raise AppError(500, "native_media_write", "音视频素材数量与实际嵌入对象不一致")
    for record in media_manifest:
        verify_embedded_media(final_package, record)
    return result, {"pages": mappings, "images": image_manifest, "media": media_manifest, "unchangedObjectSha256": untouched, "unchangedPartsSha256": preserved_parts, "animations": "original-timing-and-transition-preserved", "cleanup": "unused-template-parts-pruned"}, expected_texts, layout_pages
