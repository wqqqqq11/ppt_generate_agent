import io
import json
import zipfile
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from lxml import etree as ET
from PIL import Image
from pydantic import ValidationError

from app.core.errors import AppError
from app.core.identifiers import digest, fingerprint
from app.core.storage import LocalStorage
from app.repositories.models import NativeTemplate
from app.schemas.native_template import NativeBindings
from app.schemas.template_recognition import RecognizedObject, RecognizedPage
from app.services.generation.filling import fill_native
from app.services.pptx.media import P14
from app.services.pptx.mutations import write_bound_picture
from app.services.pptx.package import NS, Package, encoded, first, objects
from app.services.pptx.scan import scan
from app.services.templates.bindings import bindings_for_prototypes, compile_page
from app.services.templates.naming import validate_named_slide
from app.services.templates.snapshots import load_snapshot, snapshot_template
from app.services.templates.validation import validate_bindings


def image_bytes(color):
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buffer, "PNG")
    return buffer.getvalue()


def native_package(shared=None, padding_size=0):
    p, a, r, rel = (NS[key] for key in ("p", "a", "r", "rel"))

    def picture(object_id, rid, name):
        return f'<p:pic><p:nvPicPr><p:cNvPr id="{object_id}" name="{name}"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="914400" cy="914400"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'

    def slide(content, background=""):
        return f'<p:sld xmlns:p="{p}" xmlns:a="{a}" xmlns:r="{r}"><p:cSld>{background}<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>{content}</p:spTree></p:cSld><p:transition><p:fade/></p:transition></p:sld>'

    slide_ids = '<p:sldId id="256" r:id="rIdSlide1"/>'
    slide_rels = f'<Relationship Id="rIdSlide1" Type="{r}/slide" Target="slides/slide1.xml"/>'
    second_picture = picture(3, "rIdOld", "固定_装饰") if shared == "same-slide" else ""
    background = '<p:bg><p:bgPr><a:blipFill><a:blip r:embed="rIdOld"/><a:stretch><a:fillRect/></a:stretch></a:blipFill></p:bgPr></p:bg>' if shared == "background" else ""
    parts = {
        "_rels/.rels": f'<Relationships xmlns="{rel}"><Relationship Id="rIdOffice" Type="{r}/officeDocument" Target="ppt/presentation.xml"/></Relationships>',
        "ppt/slides/slide1.xml": slide(picture(2, "rIdOld", "替换图片_主图") + second_picture, background),
        "ppt/slides/_rels/slide1.xml.rels": f'<Relationships xmlns="{rel}"><Relationship Id="rIdOld" Type="{r}/image" Target="../media/original.png"/></Relationships>',
        "ppt/media/original.png": image_bytes("red"),
    }
    overrides = '<Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
    if shared == "other-slide":
        slide_ids += '<p:sldId id="257" r:id="rIdSlide2"/>'
        slide_rels += f'<Relationship Id="rIdSlide2" Type="{r}/slide" Target="slides/slide2.xml"/>'
        parts["ppt/slides/slide2.xml"] = slide(picture(2, "rIdShared", "固定_页背景"))
        parts["ppt/slides/_rels/slide2.xml.rels"] = f'<Relationships xmlns="{rel}"><Relationship Id="rIdShared" Type="{r}/image" Target="../media/original.png"/></Relationships>'
        overrides += '<Override PartName="/ppt/slides/slide2.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
    parts["ppt/presentation.xml"] = f'<p:presentation xmlns:p="{p}" xmlns:r="{r}"><p:sldIdLst>{slide_ids}</p:sldIdLst><p:sldSz cx="12192000" cy="6858000"/></p:presentation>'
    parts["ppt/_rels/presentation.xml.rels"] = f'<Relationships xmlns="{rel}">{slide_rels}</Relationships>'
    parts["[Content_Types].xml"] = '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/><Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>' + overrides + '</Types>'
    if padding_size:
        parts["padding.bin"] = b"x" * padding_size
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for name, payload in parts.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def test_package_ignores_all_former_file_byte_limits():
    payload = native_package(padding_size=4096)
    legacy_settings = SimpleNamespace(template_max_bytes=1, native_pptx_max_bytes=1, pptx_max_unpacked_bytes=1)
    package = Package(payload, legacy_settings)
    assert package.parts["padding.bin"] == b"x" * 4096
    assert Package(package.bytes(), legacy_settings).parts["padding.bin"] == b"x" * 4096


def test_empty_file_is_still_rejected_without_size_settings():
    with pytest.raises(AppError) as caught:
        Package(b"", SimpleNamespace())
    assert caught.value.code == "pptx_empty"


@pytest.mark.parametrize("shared", [None, "same-slide", "background", "other-slide"])
def test_picture_replacement_prunes_only_unreferenced_original_media(shared):
    package = Package(native_package(shared), SimpleNamespace())
    _, _, part, root = package.slides()[0]
    old_transition = ET.tostring(first(root, "./p:transition"), method="c14n")
    fixed = objects(root).get("3")
    fixed_before = ET.tostring(fixed, method="c14n") if fixed is not None else None
    shape = objects(root)["2"]
    replacement = image_bytes("blue")
    record = write_bound_picture(package, part, shape, "replace-image", replacement)
    package.parts[part] = encoded(root)
    result = Package(package.bytes(prune=True), SimpleNamespace())
    assert result.parts[record["mediaPart"]] == replacement
    assert ("ppt/media/original.png" in result.parts) == (shared is not None)
    relationship_ids = {item.get("Id") for item in result.relationships(part)}
    assert ("rIdOld" in relationship_ids) == (shared in {"same-slide", "background"})
    result_root = result.slides()[0][3]
    assert first(objects(result_root)["2"], "./p:nvPicPr/p:cNvPr").get("name") == "替换图片_主图"
    assert ET.tostring(first(result_root, "./p:transition"), method="c14n") == old_transition
    if fixed_before is not None:
        assert ET.tostring(objects(result_root)["3"], method="c14n") == fixed_before


def embedded_media_package(kind="video", *, fixed=False, modern=True, wav=False):
    """Structural OPC fixture only; no model, renderer or media service is used."""
    package = Package(native_package(), SimpleNamespace())
    part, root = "ppt/slides/slide1.xml", package.root("ppt/slides/slide1.xml")
    shape = objects(root)["2"]
    props = first(shape, "./p:nvPicPr/p:cNvPr")
    props.set("name", "固定_课堂媒体" if fixed else f"替换{'视频' if kind == 'video' else '音频'}_课堂媒体")
    ET.SubElement(props, f"{{{NS['a']}}}hlinkClick", {f"{{{NS['r']}}}id": "", "action": "ppaction://media"})
    nv = first(shape, "./p:nvPicPr/p:nvPr")
    extension = "wav" if wav else "mp4" if kind == "video" else "mp3"
    marker = ET.SubElement(nv, f"{{{NS['a']}}}{'wavAudioFile' if wav else kind + 'File'}")
    marker.set(f"{{{NS['r']}}}{'embed' if wav else 'link'}", "rIdAV")
    if modern:
        ext = ET.SubElement(ET.SubElement(nv, f"{{{NS['p']}}}extLst"), f"{{{NS['p']}}}ext", uri="{DAA4B4D4-14BD-4A4B-A880-7CD89FF1FBA6}")
        ET.SubElement(ext, f"{{{P14}}}media", {f"{{{NS['r']}}}embed": "rIdMedia"})
    rels = package.relationships(part)
    ET.SubElement(rels, f"{{{NS['rel']}}}Relationship", Id="rIdAV", Type=NS["r"] + "/" + kind, Target=f"../media/lesson.{extension}")
    if modern:
        ET.SubElement(rels, f"{{{NS['rel']}}}Relationship", Id="rIdMedia", Type="http://schemas.microsoft.com/office/2007/relationships/media", Target=f"../media/lesson.{extension}")
    package.parts["ppt/slides/_rels/slide1.xml.rels"] = encoded(rels)
    package.parts[f"ppt/media/lesson.{extension}"] = b"embedded-media-structural-fixture"
    types = package.root("[Content_Types].xml")
    ET.SubElement(types, f"{{{NS['ct']}}}Default", Extension=extension, ContentType="audio/wav" if wav else "video/mp4" if kind == "video" else "audio/mpeg")
    package.parts["[Content_Types].xml"] = encoded(types)
    timing = ET.fromstring(f'''<p:timing xmlns:p="{NS['p']}"><p:tnLst><p:par><p:cTn id="1" nodeType="tmRoot"><p:childTnLst><p:seq concurrent="1"><p:cTn id="2" nodeType="mainSeq"><p:childTnLst><p:par><p:cTn id="3" nodeType="interactiveSeq"><p:stCondLst><p:cond evt="onClick" delay="0"><p:tgtEl><p:spTgt spid="2"/></p:tgtEl></p:cond></p:stCondLst><p:childTnLst><p:{kind}><p:cMediaNode vol="75000" showWhenStopped="1"><p:cTn id="4" dur="8000" repeatCount="2000"><p:stCondLst><p:cond delay="0"/></p:stCondLst></p:cTn><p:tgtEl><p:spTgt spid="2"/></p:tgtEl></p:cMediaNode></p:{kind}><p:cmd type="call" cmd="stop"><p:cBhvr><p:cTn id="5"><p:stCondLst><p:cond evt="onEnd" delay="0"><p:tn val="4"/></p:cond></p:stCondLst></p:cTn><p:tgtEl><p:spTgt spid="2"/></p:tgtEl></p:cBhvr></p:cmd></p:childTnLst></p:cTn></p:par></p:childTnLst></p:cTn></p:seq></p:childTnLst></p:cTn></p:par></p:tnLst></p:timing>''')
    root.append(timing)
    package.parts[part] = encoded(root)
    return package.bytes()


def media_binding(payload, template_id="media"):
    scanned = scan(payload, SimpleNamespace())
    slide = scanned["slides"][0]
    choices = [RecognizedObject(objectIndex=index, usage="fixed" if obj["name"].startswith("固定_") else "dynamic", sources=[] if obj["name"].startswith("固定_") else [obj["kind"]], readingOrder=index) for index, obj in enumerate(slide["objects"])]
    role = "ending" if all(choice.usage == "fixed" for choice in choices) else "body"
    prototype = compile_page(slide, RecognizedPage(name="课堂页面", role=role, reason="原生对象用途", objects=choices))
    return bindings_for_prototypes(template_id, "课堂模板", scanned["sourceSha256"], [prototype]), scanned


@pytest.mark.parametrize("kind,modern,wav", [("video", True, False), ("video", False, False), ("audio", True, False), ("audio", False, True)])
def test_embedded_media_scan_binds_resources_poster_and_playback(kind, modern, wav):
    payload = embedded_media_package(kind, modern=modern, wav=wav)
    bindings, scanned = media_binding(payload)
    obj = scanned["slides"][0]["objects"][0]
    assert obj["kind"] == kind and obj["media"] and obj["mediaReplacementSupported"]
    assert not obj["dynamicSupported"]  # Browser image extraction must not take its poster.
    assert scanned["slides"][0]["limitations"] == []
    assert validate_named_slide(scanned["slides"][0])["2"]["kind"] == kind
    slot = bindings.prototypes[0].slots[0]
    assert bindings.schemaVersion == "2.1.0" and bindings.namingConvention == "semantic-object-names/2"
    assert slot.kind == kind and slot.operation == f"replace-{kind}"
    assert [(source.field, source.start, source.stop) for source in slot.sources] == [(kind, 0, 1)]
    assert len(slot.media.resources) == (2 if modern else 1)
    assert len({resource.part for resource in slot.media.resources}) == 1
    assert slot.media.resources[0].sha256 == digest(b"embedded-media-structural-fixture")
    assert slot.media.poster[0].part == "ppt/media/original.png"
    assert slot.media.frame == obj["frame"]
    playback, stop = slot.media.playback
    assert playback["targetObjectId"] == "2" and playback["timing"]["dur"] == "8000"
    assert playback["timing"]["repeatCount"] == "2000"
    assert any(condition["objectIds"] == ["2"] for context in playback["context"] for condition in context["conditions"])
    assert stop["attributes"]["cmd"] == "stop" and stop["conditions"][0]["timingNodeIds"] == ["4"]
    assert slot.media.actions[0]["attributes"]["action"] == "ppaction://media"
    assert validate_bindings(bindings, scanned)["valid"]
    assert NativeBindings.model_validate_json(bindings.model_dump_json()) == bindings


def test_modern_extension_alone_is_recognized_as_media_instead_of_a_picture():
    package = Package(embedded_media_package(), SimpleNamespace())
    root = package.root("ppt/slides/slide1.xml")
    marker = first(root, ".//a:videoFile")
    marker.getparent().remove(marker)
    package.parts["ppt/slides/slide1.xml"] = encoded(root)
    bindings, scanned = media_binding(package.bytes())
    assert bindings.prototypes[0].slots[0].kind == "video"
    assert len(bindings.prototypes[0].slots[0].media.resources) == 1
    assert validate_bindings(bindings, scanned)["valid"]


def test_audio_playback_can_target_its_embedded_resource_without_inventing_a_shape_target():
    package = Package(embedded_media_package("audio", modern=False, wav=True), SimpleNamespace())
    root = package.root("ppt/slides/slide1.xml")
    target = first(root, ".//p:audio/p:cMediaNode/p:tgtEl/p:spTgt")
    target.tag = f"{{{NS['p']}}}sndTgt"
    target.attrib.clear()
    target.set(f"{{{NS['r']}}}embed", "rIdAV")
    package.parts["ppt/slides/slide1.xml"] = encoded(root)
    bindings, scanned = media_binding(package.bytes())
    playback = bindings.prototypes[0].slots[0].media.playback[0]
    assert playback["targetKind"] == "resource" and playback["targetObjectId"] is None
    assert playback["targetResource"] == {"relationshipId": "rIdAV", "part": "ppt/media/lesson.wav"}
    assert validate_bindings(bindings, scanned)["valid"]


@pytest.mark.parametrize("change", ["missing-timing-target", "duplicate-timing-id"])
def test_broken_media_timeline_is_rejected(change):
    package = Package(embedded_media_package(), SimpleNamespace())
    root = package.root("ppt/slides/slide1.xml")
    if change == "missing-timing-target":
        first(root, ".//p:tn").set("val", "999")
    else:
        first(root, ".//p:cmd/p:cBhvr/p:cTn").set("id", "4")
    package.parts["ppt/slides/slide1.xml"] = encoded(root)
    with pytest.raises(AppError) as caught:
        scan(package.bytes(), SimpleNamespace())
    assert caught.value.code == "pptx_media_invalid" and caught.value.details["objectId"] == "2"


@pytest.mark.parametrize("attribute", ["hidden", "rotation", "group"])
def test_unsafe_dynamic_media_geometry_and_fixed_group_boundary_are_rejected(attribute):
    package = Package(embedded_media_package(), SimpleNamespace())
    root = package.root("ppt/slides/slide1.xml")
    shape = objects(root)["2"]
    if attribute == "hidden":
        first(shape, "./p:nvPicPr/p:cNvPr").set("hidden", "1")
    elif attribute == "rotation":
        first(shape, "./p:spPr/a:xfrm").set("rot", "60000")
    else:
        group = ET.fromstring(f'<p:grpSp xmlns:p="{NS["p"]}" xmlns:a="{NS["a"]}"><p:nvGrpSpPr><p:cNvPr id="3" name="固定_媒体组合"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="914400" cy="914400"/><a:chOff x="0" y="0"/><a:chExt cx="914400" cy="914400"/></a:xfrm></p:grpSpPr></p:grpSp>')
        first(root, "./p:cSld/p:spTree").append(group)
        group.append(shape)
    package.parts["ppt/slides/slide1.xml"] = encoded(root)
    scanned = scan(package.bytes(), SimpleNamespace())
    with pytest.raises(AppError) as caught:
        validate_named_slide(scanned["slides"][0])
    assert caught.value.code == ("template_fixed_group" if attribute == "group" else "template_named_operation")
    if attribute == "group":
        first(shape, "./p:nvPicPr/p:cNvPr").set("name", "Movie 1")
        package.parts["ppt/slides/slide1.xml"] = encoded(root)
        inherited = scan(package.bytes(), SimpleNamespace())
        assert validate_named_slide(inherited["slides"][0])["2"] == {"kind": "fixed", "hint": "媒体组合", "inherited": True}


def test_multiple_media_objects_have_independent_sources_and_shared_resource_identity():
    package = Package(embedded_media_package(), SimpleNamespace())
    root = package.root("ppt/slides/slide1.xml")
    second = ET.fromstring(encoded(objects(root)["2"]))
    props = first(second, "./p:nvPicPr/p:cNvPr")
    props.set("id", "3")
    props.set("name", "替换视频_第二段")
    first(root, "./p:cSld/p:spTree").append(second)
    package.parts["ppt/slides/slide1.xml"] = encoded(root)
    bindings, scanned = media_binding(package.bytes())
    slots = bindings.prototypes[0].slots
    assert [(slot.sources[0].start, slot.sources[0].stop) for slot in slots] == [(0, 1), (1, 2)]
    assert slots[0].media.resources[0].sha256 == slots[1].media.resources[0].sha256
    assert slots[1].media.objectId == "3" and slots[1].media.playback == []
    assert validate_bindings(bindings, scanned)["valid"]


def test_fixed_media_is_recorded_and_can_read_legacy_binding_without_rewriting():
    bindings, scanned = media_binding(embedded_media_package(fixed=True))
    page = bindings.prototypes[0]
    assert not page.slots and page.objects[0].media.kind == "video"
    assert validate_bindings(bindings, scanned)["valid"]
    legacy = bindings.model_dump(mode="json")
    legacy.update(schemaVersion="2.0.0", namingConvention="semantic-object-names/1")
    legacy["prototypes"][0]["objects"][0].pop("media")
    restored = NativeBindings.model_validate(legacy)
    assert restored.model_dump(mode="json") == legacy
    assert fingerprint(restored.model_dump(mode="json")) == fingerprint(legacy)
    assert validate_bindings(restored, scanned)["valid"]


@pytest.mark.parametrize("change", ["resource", "poster", "frame", "playback"])
def test_media_binding_tampering_is_detected(change):
    bindings, scanned = media_binding(embedded_media_package())
    media = bindings.prototypes[0].slots[0].media
    if change == "resource":
        media.resources[0].sha256 = "0" * 64
    elif change == "poster":
        media.poster[0].sha256 = "0" * 64
    elif change == "frame":
        media.frame["w"] += 1
    else:
        media.playback[0]["timing"]["dur"] = "99"
    assert any(issue["code"] == "media_metadata" for issue in validate_bindings(bindings, scanned)["issues"])


@pytest.mark.parametrize("change", ["missing-reference", "wrong-relation", "conflicting-kind", "empty-file"])
def test_invalid_media_references_fail_with_object_location(change):
    package = Package(embedded_media_package(), SimpleNamespace())
    root = package.root("ppt/slides/slide1.xml")
    rels = package.relationships("ppt/slides/slide1.xml")
    if change == "missing-reference":
        first(root, ".//a:videoFile").set(f"{{{NS['r']}}}link", "rIdMissing")
    elif change == "wrong-relation":
        next(node for node in rels if node.get("Id") == "rIdAV").set("Type", NS["r"] + "/image")
    elif change == "conflicting-kind":
        types = package.root("[Content_Types].xml")
        next(node for node in types if node.get("Extension") == "mp4").set("ContentType", "audio/mp4")
        package.parts["[Content_Types].xml"] = encoded(types)
    else:
        package.parts["ppt/media/lesson.mp4"] = b""
    package.parts["ppt/slides/slide1.xml"] = encoded(root)
    package.parts["ppt/slides/_rels/slide1.xml.rels"] = encoded(rels)
    with pytest.raises(AppError) as caught:
        scan(package.bytes(), SimpleNamespace())
    assert caught.value.code == "pptx_media_invalid"
    assert caught.value.details["objectId"] == "2" and caught.value.details["pageNumber"] == 1


def test_native_alternate_media_resources_are_retained():
    package = Package(embedded_media_package(), SimpleNamespace())
    rels = package.relationships("ppt/slides/slide1.xml")
    next(node for node in rels if node.get("Id") == "rIdMedia").set("Target", "../media/alternate.mp4")
    package.parts["ppt/media/alternate.mp4"] = b"alternate embedded representation"
    package.parts["ppt/slides/_rels/slide1.xml.rels"] = encoded(rels)
    bindings, scanned = media_binding(package.bytes())
    assert {resource.part for resource in bindings.prototypes[0].slots[0].media.resources} == {"ppt/media/lesson.mp4", "ppt/media/alternate.mp4"}
    assert validate_bindings(bindings, scanned)["valid"]


def test_external_media_is_rejected_and_other_office_actions_are_not_whitelisted():
    package = Package(embedded_media_package(), SimpleNamespace())
    rels = package.relationships("ppt/slides/slide1.xml")
    relation = next(node for node in rels if node.get("Id") == "rIdAV")
    relation.set("TargetMode", "External")
    relation.set("Target", "https://example.invalid/video.mp4")
    package.parts["ppt/slides/_rels/slide1.xml.rels"] = encoded(rels)
    with pytest.raises(AppError) as external:
        scan(package.bytes(), SimpleNamespace())
    assert external.value.code == "pptx_external_resource"
    package = Package(embedded_media_package(), SimpleNamespace())
    root = package.root("ppt/slides/slide1.xml")
    first(root, ".//a:hlinkClick").set("action", "ppaction://program")
    package.parts["ppt/slides/slide1.xml"] = encoded(root)
    scanned = scan(package.bytes(), SimpleNamespace())
    assert scanned["slides"][0]["limitations"]
    with pytest.raises(AppError) as unsafe:
        validate_named_slide(scanned["slides"][0])
    assert unsafe.value.code == "template_named_operation"


def test_media_names_sources_and_protocol_cannot_change_native_type():
    bindings, scanned = media_binding(embedded_media_package())
    obj = scanned["slides"][0]["objects"][0]
    obj["name"] = "替换图片_视频封面"
    with pytest.raises(AppError):
        validate_named_slide(scanned["slides"][0])
    raw = bindings.model_dump(mode="json")
    raw["prototypes"][0]["slots"][0]["sources"][0]["field"] = "audio"
    with pytest.raises(ValidationError):
        NativeBindings.model_validate(raw)
    raw = bindings.model_dump(mode="json")
    raw.update(schemaVersion="2.0.0", namingConvention="semantic-object-names/1")
    with pytest.raises(ValidationError):
        NativeBindings.model_validate(raw)
    with pytest.raises(AppError) as pending:
        fill_native(b"", bindings, scanned, None, [SimpleNamespace(prototype=bindings.prototypes[0])], None, None)
    assert pending.value.code == "native_materials_pending"


def register_native_template(app, settings, template_id, payload):
    bindings, scanned = media_binding(payload, template_id)
    packed = bindings.model_dump(mode="json")
    binding_sha = fingerprint(packed)
    pair = fingerprint({"sourceSha256": digest(payload), "bindingsSha256": binding_sha})
    base = f"data/native-templates/{template_id}/packages/{pair}"
    storage = LocalStorage(settings.data_root)
    storage.publish(f"{base}/template.pptx", payload)
    storage.publish(f"{base}/bindings.json", json.dumps(packed, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
    pinned = {"templateId": template_id, "sourceKey": f"{base}/template.pptx", "sourceSha256": digest(payload), "bindingsKey": f"{base}/bindings.json", "bindingsSha256": binding_sha, "packageFingerprint": pair}
    with app.state.sessions() as db:
        db.add(NativeTemplate(id=template_id, name="课堂模板", status="enabled", etag=pair, source_key=pinned["sourceKey"], source_sha256=digest(payload), scan=scanned, bindings=packed, active_input=pinned, report={"stage": "complete"}))
        db.commit()
    return pinned


def test_versioned_snapshots_keep_original_bytes_and_allow_media_outline_planning(environment):
    app, settings = environment
    media_payload = embedded_media_package()
    media_input = register_native_template(app, settings, "media", media_payload)
    image_input = register_native_template(app, settings, "images", native_package())
    payload, bindings, _ = load_snapshot(media_input, settings)
    assert payload == media_payload and bindings.schemaVersion == "2.1.0"
    assert load_snapshot(image_input, settings)[1].schemaVersion == "2.0.0"
    with TestClient(app) as client:
        catalog = {item["id"]: item for item in client.get("/api/templates?enabled=true").json()}
        assert catalog["images"]["generationReady"] is True
        assert catalog["media"]["generationReady"] is True
    with app.state.sessions() as db:
        assert snapshot_template(db, settings, "auto") == media_input
        assert snapshot_template(db, settings, "media") == media_input
