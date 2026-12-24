"""Read embedded Office media and its native playback graph without rewriting it."""

import copy
import posixpath

from lxml import etree as ET

from app.core.errors import AppError
from app.core.identifiers import digest, new_id
from app.services.pptx.package import NS, encoded, first, rels_name, resolve, xpath

P14 = "http://schemas.microsoft.com/office/powerpoint/2010/main"
MEDIA_RELATIONSHIPS = {
    NS["r"] + "/audio": "audio",
    NS["r"] + "/video": "video",
    "http://schemas.microsoft.com/office/2007/relationships/media": "media",
}


def _raw(node):
    return ET.tostring(node, encoding="unicode", with_tail=False)


def _fail(message, part, object_id, **details):
    raise AppError(422, "pptx_media_invalid", message, part=part, objectId=object_id, **details)


def _content_type(package, part):
    types = package.root("[Content_Types].xml")
    override = next((node.get("ContentType") for node in types if node.get("PartName") == "/" + part), None)
    if override:
        return override
    extension = part.rsplit(".", 1)[-1].lower()
    return next((node.get("ContentType") for node in types if node.get("Extension", "").lower() == extension), "")


def _nodes(shape):
    nv = first(shape, "./*/p:nvPr")
    if nv is None:
        return []
    return [node for node in nv.iter() if node.tag in {
        f"{{{NS['a']}}}videoFile", f"{{{NS['a']}}}audioFile",
        f"{{{NS['a']}}}wavAudioFile", f"{{{P14}}}media",
    }]


def is_media_action(node, shape):
    """Only the media object's own Office play action is exempt from action bans."""
    props = first(shape, "./*/p:cNvPr")
    return (
        bool(_nodes(shape)) and node.getparent() is props
        and node.tag == f"{{{NS['a']}}}hlinkClick"
        and node.get("action") == "ppaction://media"
        and not node.get(f"{{{NS['r']}}}id")
    )


def unsupported_links(shape):
    return [node for node in xpath(shape, ".//a:hlinkClick | .//a:hlinkMouseOver") if not is_media_action(node, shape)]


def _conditions(container):
    records = []
    for group in xpath(container, "./p:stCondLst | ./p:endCondLst | ./p:prevCondLst | ./p:nextCondLst | ./p:endSync"):
        records.append({
            "kind": ET.QName(group).localname,
            "objectIds": list(dict.fromkeys(xpath(group, ".//p:spTgt/@spid"))),
            "timingNodeIds": list(dict.fromkeys(xpath(group, ".//p:tn/@val"))),
            "xml": _raw(group),
        })
    return records


def _playback(root, part, object_id, resource_parts, relations):
    records = []
    timing_ids = xpath(root, ".//p:timing//p:cTn/@id")
    if len(timing_ids) != len(set(timing_ids)):
        _fail("音视频所在页面的播放时间节点标识重复", part, object_id)
    for target in xpath(root, ".//p:timing//p:tn/@val"):
        if target not in timing_ids:
            _fail("音视频所在页面引用了不存在的播放时间节点", part, object_id, timingNodeId=target)
    # Media behaviour and explicit play/pause/stop commands both target shapes.
    for node in xpath(root, ".//p:timing//p:audio | .//p:timing//p:video | .//p:timing//p:cmd"):
        target = first(node, "./p:cMediaNode/p:tgtEl/* | ./p:cBhvr/p:tgtEl/*")
        if target is None:
            continue
        target_kind, target_resource = "shape", None
        if target.tag == f"{{{NS['p']}}}sndTgt":
            rid = target.get(f"{{{NS['r']}}}embed")
            relation = relations.get(rid)
            if relation is None or relation.get("TargetMode") == "External" or MEDIA_RELATIONSHIPS.get(relation.get("Type")) not in {"audio", "media"}:
                _fail("播放时间线的声音目标未引用有效的嵌入式音频", part, object_id, relationshipId=rid)
            destination = resolve(part, relation.get("Target", ""))
            if destination not in resource_parts:
                continue
            target_kind, target_resource = "resource", {"relationshipId": rid, "part": destination}
        elif target.tag != f"{{{NS['p']}}}spTgt" or target.get("spid") != object_id:
            continue
        context = []
        for ancestor in reversed(list(node.iterancestors())):
            if ancestor.tag not in {f"{{{NS['p']}}}par", f"{{{NS['p']}}}seq", f"{{{NS['p']}}}cTn"}:
                continue
            timing = ancestor if ancestor.tag == f"{{{NS['p']}}}cTn" else first(ancestor, "./p:cTn")
            conditions = _conditions(ancestor)
            if timing is not None and timing is not ancestor:
                conditions += _conditions(timing)
            context.append({"kind": ET.QName(ancestor).localname, "sourcePath": root.getroottree().getpath(ancestor), "attributes": dict(ancestor.attrib), "timing": dict(timing.attrib) if timing is not None else {}, "conditions": conditions})
        timing = first(node, "./p:cMediaNode/p:cTn | ./p:cBhvr/p:cTn")
        records.append({
            "kind": ET.QName(node).localname, "targetKind": target_kind,
            "targetObjectId": object_id if target_kind == "shape" else None,
            "targetResource": target_resource,
            "sourcePath": root.getroottree().getpath(node),
            "attributes": dict(node.attrib),
            "timing": dict(timing.attrib) if timing is not None else {},
            "conditions": _conditions(timing) if timing is not None else [],
            "context": context, "xml": _raw(node),
        })
    return records


def scan_media(package, part, root, shape, object_id, frame):
    nodes = _nodes(shape)
    if not nodes:
        return None
    relations = {node.get("Id"): node for node in package.relationships(part)}
    resources, declared_kinds, extensions = {}, set(), []
    for node in nodes:
        local = ET.QName(node).localname
        declared = "video" if local == "videoFile" else "audio" if local in {"audioFile", "wavAudioFile"} else None
        if declared:
            declared_kinds.add(declared)
        extensions.append({"element": node.tag, "attributes": dict(node.attrib), "xml": _raw(node)})
        references = [(key, value) for key, value in node.attrib.items() if key in {f"{{{NS['r']}}}embed", f"{{{NS['r']}}}link"}]
        if not references:
            _fail("嵌入式音视频对象缺少资源引用", part, object_id, element=local)
        for attribute, rid in references:
            relation = relations.get(rid)
            if relation is None or relation.get("TargetMode") == "External":
                _fail("音视频资源关系不存在或不是嵌入式资源", part, object_id, relationshipId=rid)
            relationship_type = relation.get("Type", "")
            relation_kind = MEDIA_RELATIONSHIPS.get(relationship_type)
            if relation_kind is None or declared and relation_kind not in {declared, "media"}:
                _fail("音视频对象的资源关系类型不一致", part, object_id, relationshipId=rid)
            destination = resolve(part, relation.get("Target", ""))
            payload = package.parts.get(destination)
            content_type = _content_type(package, destination)
            if not payload or not content_type:
                _fail("音视频资源为空、缺失或没有声明内容类型", part, object_id, relationshipId=rid)
            mime_kind = content_type.split("/", 1)[0]
            if mime_kind in {"audio", "video"}:
                declared_kinds.add(mime_kind)
            elif content_type != "application/octet-stream":
                _fail("音视频资源的内容类型无效", part, object_id, contentType=content_type)
            if relation_kind in {"audio", "video"}:
                declared_kinds.add(relation_kind)
            resource = resources.setdefault(rid, {
                "relationshipId": rid, "relationshipType": relationship_type,
                "part": destination, "sha256": digest(payload), "contentType": content_type,
                "sizeBytes": len(payload), "references": [],
            })
            resource["references"].append({"element": node.tag, "attribute": attribute})
    if len(declared_kinds) != 1:
        _fail("无法唯一确定音视频类型，或多个媒体声明相互冲突", part, object_id)
    posters = []
    for blip in xpath(shape, "./p:blipFill/a:blip | ./p:spPr/a:blipFill/a:blip"):
        rid = blip.get(f"{{{NS['r']}}}embed")
        relation = relations.get(rid)
        if relation is None or relation.get("TargetMode") == "External" or relation.get("Type") != NS["r"] + "/image":
            _fail("音视频封面必须引用有效的包内图片", part, object_id, relationshipId=rid)
        destination = resolve(part, relation.get("Target", ""))
        if not package.parts.get(destination) or not _content_type(package, destination).startswith("image/"):
            _fail("音视频封面为空或内容类型无效", part, object_id, relationshipId=rid)
        posters.append({"relationshipId": rid, "part": destination, "sha256": digest(package.parts[destination])})
    actions = [{"element": node.tag, "attributes": dict(node.attrib), "xml": _raw(node)} for node in xpath(shape, "./*/p:cNvPr/a:hlinkClick | ./*/p:cNvPr/a:hlinkMouseOver")]
    return {"objectId": object_id, "kind": next(iter(declared_kinds)), "resources": list(resources.values()), "poster": posters, "frame": frame, "playback": _playback(root, part, object_id, {resource["part"] for resource in resources.values()}, relations), "actions": actions, "extensions": extensions}


def replace_embedded_media(package, part, root, shape, slot, prepared, db, settings):
    """Retarget owned relationships; preserve shape, geometry and timing IDs."""
    from app.services.materials.native_media import media_bytes
    from app.services.pptx.images import image_canvas
    from app.services.pptx.mutations import write_bound_picture

    if prepared is None or (prepared.slotId, prepared.objectId, prepared.kind) != (slot.id, slot.target.objectId, slot.kind):
        raise AppError(409, "native_media_binding", "音视频区域缺少对应的真实素材，不能保留模板示例", slotId=slot.id)
    payload = media_bytes(prepared.asset, db, settings)
    extensions = {"audio/wav": "wav", "video/mp4": "mp4"}
    extension = extensions.get(prepared.asset.mediaType)
    if extension is None:
        raise AppError(422, "native_media_format", "音视频填充仅接受已核对的 WAV 或 MP4 素材")
    destination = f"ppt/media/native-{prepared.asset.sha256}.{extension}"
    package.parts[destination] = payload
    rels = package.relationships(part)
    media_nodes = _nodes(shape)
    references = {value for node in media_nodes for key, value in node.attrib.items() if key in {f"{{{NS['r']}}}embed", f"{{{NS['r']}}}link"}}
    if not references:
        raise AppError(422, "native_media_binding", "模板对象没有可替换的原生音视频关系", slotId=slot.id)
    declared_references = set(references)
    original_parts = {resolve(part, item.get("Target")) for item in rels if item.get("Id") in references}
    sound_references = {node.get(f"{{{NS['r']}}}embed") for node in xpath(root, ".//p:timing//p:sndTgt")}
    references.update(item.get("Id") for item in rels if item.get("Id") in sound_references and item.get("TargetMode") != "External" and resolve(part, item.get("Target")) in original_parts)
    if references & sound_references:
        from app.services.pptx.package import objects
        for other in objects(root).values():
            if other is shape:
                continue
            peer_ids = {value for node in _nodes(other) for key, value in node.attrib.items() if key.startswith("{" + NS["r"] + "}")}
            if any(item.get("Id") in peer_ids and item.get("TargetMode") != "External" and resolve(part, item.get("Target")) in original_parts for item in rels):
                raise AppError(422, "native_media_shared_playback", "播放时间线引用了多个对象共享的声音资源，请在源模板拆分后再替换", slotId=slot.id)
    own_nodes = set(shape.iter())
    records = []
    for rid in sorted(references):
        relation = next((item for item in rels if item.get("Id") == rid), None)
        if relation is None or relation.get("TargetMode") == "External" or relation.get("Type") not in MEDIA_RELATIONSHIPS:
            raise AppError(422, "native_media_binding", "原生音视频关系无效", slotId=slot.id)
        # A relationship shared by another shape must stay bound to its source.
        outside = [node for node in root.iter() if node not in own_nodes and any(value == rid and key.startswith("{" + NS["r"] + "}") for key, value in node.attrib.items())]
        sound_targets = [node for node in outside if node.tag == f"{{{NS['p']}}}sndTgt"]
        peers = [node for node in outside if node not in sound_targets]
        output_rid = rid
        if peers:
            if sound_targets:
                raise AppError(422, "native_media_shared_playback", "共享音频资源同时被播放时间线引用，无法唯一绑定替换对象，请在源模板拆分资源", slotId=slot.id)
            relation = copy.deepcopy(relation)
            output_rid = "rIdMedia" + new_id()
            relation.set("Id", output_rid)
            rels.append(relation)
            for node in media_nodes:
                for key, value in list(node.attrib.items()):
                    if key.startswith("{" + NS["r"] + "}") and value == rid:
                        node.set(key, output_rid)
        relation.set("Target", posixpath.relpath(destination, posixpath.dirname(part)))
        records.append({"relationshipId": output_rid, "relationshipType": relation.get("Type"), "part": destination, "sha256": digest(payload), "declared": rid in declared_references})
    package.parts[rels_name(part)] = encoded(rels)
    types = package.root("[Content_Types].xml")
    if not any(node.get("PartName") == "/" + destination for node in types):
        ET.SubElement(types, f"{{{NS['ct']}}}Override", PartName="/" + destination, ContentType=prepared.asset.mediaType)
        package.parts["[Content_Types].xml"] = encoded(types)
    poster = None
    # Template trim offsets describe its example file. New teaching media uses
    # the full generated file, while timing and trigger nodes remain unchanged.
    for trim in shape.iter(f"{{{P14}}}trim"):
        trim.set("st", "0")
        trim.set("end", "0")
    if prepared.kind == "video":
        if prepared.poster is None:
            raise AppError(409, "native_media_poster", "生成视频缺少真实封面")
        frame = slot.media.frame
        poster_bytes, _ = image_canvas(media_bytes(prepared.poster, db, settings), frame, "contain", trim=False, inset_ratio=0)
        poster = write_bound_picture(package, part, shape, "replace-image", poster_bytes, frame=frame, description=slot.purpose)
    return {"slotId": slot.id, "objectId": prepared.objectId, "kind": prepared.kind, "assetId": prepared.asset.id, "sourceAssetId": prepared.sourceAsset.id if prepared.sourceAsset else prepared.asset.id, "sourceSha256": prepared.sourceAsset.sha256 if prepared.sourceAsset else prepared.asset.sha256, "mediaPart": destination, "mediaSha256": digest(payload), "durationSeconds": prepared.durationSeconds, "resources": records, "poster": poster, "trim": "full-generated-file"}


def verify_embedded_media(package, record):
    root = package.root(record["slidePart"])
    from app.services.pptx.package import objects
    shape = objects(root).get(record["objectId"])
    observed = scan_media(package, record["slidePart"], root, shape, record["objectId"], None) if shape is not None else None
    if observed is None or observed["kind"] != record["kind"] or any(item["part"] != record["mediaPart"] or item["sha256"] != record["mediaSha256"] for item in observed["resources"]) or {item["relationshipId"] for item in observed["resources"]} != {item["relationshipId"] for item in record["resources"] if item["declared"]}:
        raise AppError(500, "native_media_write", "真实音视频资源未完整嵌入最终 PPTX", pageId=record["pageId"], slotId=record["slotId"])
    relationships = {item.get("Id"): item for item in package.relationships(record["slidePart"])}
    for resource in record["resources"]:
        relation = relationships.get(resource["relationshipId"])
        if relation is None or relation.get("TargetMode") == "External" or resolve(record["slidePart"], relation.get("Target")) != record["mediaPart"] or digest(package.parts.get(record["mediaPart"], b"")) != record["mediaSha256"]:
            raise AppError(500, "native_media_write", "音视频播放关系未完整保留", slotId=record["slotId"])
    poster = record.get("poster")
    if poster and not any(item["part"] == poster["mediaPart"] and item["sha256"] == poster["mediaSha256"] for item in observed["poster"]):
        raise AppError(500, "native_media_poster", "最终 PPTX 视频封面与真实素材不一致", slotId=record["slotId"])
