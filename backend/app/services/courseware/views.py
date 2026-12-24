"""Derive and cache browser views of immutable native PPTX revisions."""

import copy
import io
import json
import logging

from filelock import FileLock, Timeout
from lxml import etree as ET
from PIL import Image

from app.core.errors import AppError
from app.core.identifiers import digest
from app.core.storage import LocalStorage
from app.services.courseware.revisions import revision_bytes
from app.services.pptx.mutations import image_fill, read_image, replace_text, write_image
from app.services.pptx.package import NS, Package, encoded, first, objects, rels_name, xpath
from app.services.pptx.render import render_native
from app.services.pptx.scan import scan
from app.services.pptx.transitions import browser_transition
from app.services.pptx.browser_media import browser_media_playback

logger = logging.getLogger("ppt_agent.native_web")
POLICY = "browser-native/4"
PREVIOUS_POLICY = "browser-native/3"


def _frame(frame, width, height):
    return {"x": frame["x"] / width * 100, "y": frame["y"] / height * 100, "w": frame["w"] / width * 100, "h": frame["h"] / height * 100}


def _text_style(obj, width, shape):
    style = obj["styles"][0]
    scale = 1280 / (width / 12700)
    paragraph = first(shape, "./p:txBody/a:p/a:pPr")
    body = first(shape, "./p:txBody/a:bodyPr")
    run = first(shape, "./p:txBody/a:p/a:r/a:rPr")
    return {
        "fontSize": f"{(style['fontSizePt'] or 20) * scale}px",
        "fontFamily": style["eastAsianFont"] or style["fontFamily"] or "sans-serif",
        "color": style["color"] or "#243746", "lineHeight": f"{(style['lineHeightPt'] or 24) * scale}px",
        "fontWeight": "700" if run is not None and run.get("b") == "1" else "400",
        "fontStyle": "italic" if run is not None and run.get("i") == "1" else "normal",
        "textAlign": {"ctr": "center", "r": "right"}.get(paragraph.get("algn") if paragraph is not None else None, "left"),
        "justifyContent": {"ctr": "center", "b": "flex-end"}.get(body.get("anchor") if body is not None else None, "flex-start"),
        "padding": " ".join(f"{style['marginsEmu'][key] / 12700 * scale}px" for key in ("tIns", "rIns", "bIns", "lIns")),
    }


def _build_view(payload, settings):
    package = Package(payload, settings)
    scanned = scan(payload, settings)
    storage = LocalStorage(settings.data_root)
    pages = []
    roots = {sid: (part, root) for sid, _, part, root in package.slides()}
    for slide in scanned["slides"]:
        part, root = roots[slide["slideId"]]
        by_id = objects(root)
        page = {"id": slide["slideId"], "title": f"第 {slide['pageNumber']} 页", "objects": [], "warnings": [], "transition": browser_transition(root).model_dump(mode="json")}
        media_shapes = []
        for obj in slide["objects"]:
            shape = by_id[obj["id"]]
            frame = obj["frame"]
            if obj["hidden"]:
                continue
            if obj.get("mediaInfo"):
                inline_media = bool(frame and frame["w"] and frame["h"] and not obj["grouped"] and not frame["rotation"])
                if not inline_media:
                    page["warnings"].append(f"{obj['name']}的组合或旋转外观保留在原生背景中，可通过音视频控件播放。")
                media_frame = _frame(frame, scanned["widthEmu"], scanned["heightEmu"]) if frame and frame["w"] and frame["h"] else {"x": 0, "y": 0, "w": 1, "h": 1}
                media = obj["mediaInfo"]
                resource = next((item for item in media["resources"] if item["relationshipType"].endswith("/media")), media["resources"][0])
                extension = resource["part"].rsplit(".", 1)[-1].lower()
                if not extension.isalnum() or len(extension) > 10:
                    extension = "bin"
                media_key = f"data/native-web-media/{resource['sha256']}.{extension}"
                media_type = resource["contentType"]
                if media_type == "application/octet-stream":
                    media_type = {"mp4": "video/mp4" if media["kind"] == "video" else "audio/mp4", "m4a": "audio/mp4", "wav": "audio/wav", "mp3": "audio/mpeg", "webm": f"{media['kind']}/webm", "ogg": f"{media['kind']}/ogg"}.get(extension, media_type)
                storage.publish(media_key, package.parts[resource["part"]])
                steps = [item["clickStep"] for item in obj["animations"] if item.get("presetClass") == "entr" and item.get("clickStep") is not None]
                playback = browser_media_playback(root, media)
                record = {"id": obj["id"], "name": obj["name"], "kind": media["kind"], "frame": media_frame, "inlineMedia": inline_media, "canEditText": False, "canTransform": False, "canDelete": False, "entranceStep": min(steps) if steps else None, "mediaFileKey": media_key, "mediaFileSha256": resource["sha256"], "mediaType": media_type, "playback": playback.model_dump(mode="json"), "limitation": "保留原生音视频区域和播放关联；媒体的替换与裁剪请修改源模板。"}
                if media["poster"]:
                    try:
                        poster, _ = read_image(package, part, shape)
                        with Image.open(io.BytesIO(poster)) as image:
                            if image.width * image.height > 24_000_000:
                                raise AppError(422, "web_media_poster", "视频封面像素超过网页上限")
                            image.thumbnail((1920, 1920))
                            output = io.BytesIO()
                            image.convert("RGBA").save(output, "PNG")
                        poster = output.getvalue()
                        poster_sha = digest(poster)
                        storage.publish(f"data/native-web-media/{poster_sha}.png", poster)
                        record["posterSha256"] = poster_sha
                    except (OSError, ValueError, AppError):
                        page["warnings"].append(f"{obj['name']}的原生封面无法直接显示，仍可尝试播放媒体。")
                page["warnings"].extend(playback.warnings)
                page["objects"].append(record)
                if inline_media:
                    media_shapes.append(shape)
                continue
            if not frame or not frame["w"] or not frame["h"]:
                continue
            image = image_fill(shape) is not None
            if not image and not obj["text"].strip():
                continue
            geometry = first(shape, "./p:spPr/a:prstGeom")
            if image and (obj["text"].strip() or xpath(shape, "./p:spPr/a:custGeom") or geometry is not None and geometry.get("prst") != "rect"):
                page["warnings"].append(f"{obj['name']}包含非矩形图片外观或叠加文字，作为原生背景保留。")
                continue
            if not image and (not obj["styles"] or any(not style["fontSizePt"] or not style["lineHeightPt"] for style in obj["styles"])):
                page["warnings"].append(f"{obj['name']}的有效文字样式无法完整读取，作为原生背景保留。")
                continue
            if not obj["dynamicSupported"] or frame["rotation"]:
                page["warnings"].append(f"{obj['name']}作为原生背景保留，组合、旋转及复杂对象暂不直接编辑。")
                continue
            # Keep decorated shapes in the native background; their text can
            # still be edited, but moving the text alone would detach its fill.
            decorated = not image and bool(xpath(shape, "./p:spPr/a:solidFill | ./p:spPr/a:gradFill | ./p:spPr/a:pattFill | ./p:spPr/a:custGeom | ./p:spPr/a:ln[not(a:noFill)] | ./p:style"))
            entrances = [a for a in obj["animations"] if a["presetClass"] == "entr"]
            steps = [a["clickStep"] for a in entrances if a.get("clickStep") is not None]
            record = {"id": obj["id"], "name": obj["name"], "kind": "image" if image else "text", "frame": _frame(frame, scanned["widthEmu"], scanned["heightEmu"]), "text": obj["text"], "canEditText": not image and all(obj["uniformRuns"]) and not any(a["scope"] == "characters" for a in obj["animations"]), "canDelete": not bool(obj["animations"]), "entranceStep": min(steps) if steps else 0 if entrances else None, "limitation": ""}
            record["canTransform"] = not decorated
            if decorated:
                record["canDelete"] = False
                record["limitation"] = "文字可修改；为保留原生形状外观，此对象的位置、尺寸及删除暂不开放。"
            if xpath(root, f".//a:stCxn[@id='{obj['id']}'] | .//a:endCxn[@id='{obj['id']}']"):
                record["canDelete"] = False
            if image:
                try:
                    data, crop = read_image(package, part, shape)
                    with Image.open(io.BytesIO(data)) as source:
                        if source.format not in {"PNG", "JPEG", "WEBP"} or source.getexif().get(274, 1) != 1:
                            raise AppError(422, "web_image_unsupported", "此图片格式或方向暂不支持直接编辑")
                        if source.width * source.height > 24_000_000:
                            raise AppError(422, "web_image_unsupported", "图片像素超过网页编辑上限")
                        converted = io.BytesIO()
                        source.convert("RGBA").save(converted, "PNG")
                        record.update(imageWidth=source.width, imageHeight=source.height)
                    data = converted.getvalue()
                    media_sha = digest(data)
                    storage.publish(f"data/native-web-media/{media_sha}.png", data)
                    record.update(mediaSha256=media_sha, crop=crop)
                except (OSError, ValueError, AppError) as error:
                    page["warnings"].append(f"{obj['name']}的图片格式或填充方式暂不直接编辑，原对象保留。")
                    logger.info("native_web_image_retained object_id=%s error_type=%s", obj["id"], type(error).__name__)
                    continue
                blank = io.BytesIO()
                Image.new("RGBA", (1, 1), (0, 0, 0, 0)).save(blank, "PNG")
                write_image(package, part, shape, blank.getvalue())
            else:
                record["style"] = _text_style(obj, scanned["widthEmu"], shape)
                if not record["canEditText"]:
                    record["limitation"] += "此文字含混合格式或字符动画，直接改字暂不支持。"
                replace_text(shape, None, [])
            page["objects"].append(record)
        visible_ids = {obj["id"] for obj in page["objects"] if obj.get("inlineMedia", True)}
        if any(cue.get("triggerObjectId") and cue["triggerObjectId"] not in visible_ids for obj in page["objects"] for cue in (obj.get("playback") or {}).get("cues", [])):
            page["warnings"].append("部分播放触发对象保留在原生背景中，请使用音视频播放控件。")
        page["warnings"] = list(dict.fromkeys(page["warnings"]))
        for shape in media_shapes:
            shape.getparent().remove(shape)
        if media_shapes:
            # This static background is a derivative, never the revision PPTX.
            # Its removed media must not leave animation targets in the renderer.
            timing = first(root, "./p:timing")
            if timing is not None:
                root.remove(timing)
            used = {value for node in root.iter() for key, value in node.attrib.items() if key.startswith("{" + NS["r"] + "}")}
            relations = package.relationships(part)
            for relation in list(relations):
                if relation.get("Id") not in used and relation.get("Type", "").endswith(("/image", "/audio", "/video", "/media")):
                    relations.remove(relation)
            package.parts[rels_name(part)] = encoded(relations)
        package.parts[part] = encoded(root)
        pages.append(page)
    background = render_native(package.bytes(prune=True), settings, len(pages))
    for index, page in enumerate(pages):
        page["backgroundKey"] = background["pageKeys"][index]
    return {"policy": POLICY, "sourceSha256": digest(payload), "aspect": scanned["widthEmu"] / scanned["heightEmu"], "pages": pages}


def _upgrade_view(previous, payload, settings):
    """Reuse existing canvas/background assets; only derive new playback metadata."""
    slides = Package(payload, settings).slides()
    if [page.get("id") for page in previous.get("pages", [])] != [slide[0] for slide in slides]:
        raise AppError(409, "web_view_changed", "已有网页画布的页序与原生修订不一致")
    if any(xpath(root, ".//*[local-name()='videoFile' or local-name()='audioFile' or local-name()='wavAudioFile' or local-name()='media']") for _, _, _, root in slides):
        return _build_view(payload, settings)
    upgraded = copy.deepcopy(previous)
    for page, (_, _, _, root) in zip(upgraded["pages"], slides, strict=True):
        page["transition"] = browser_transition(root).model_dump(mode="json")
    upgraded["policy"] = POLICY
    return upgraded


def web_view(row, settings):
    storage = LocalStorage(settings.data_root)
    key = f"data/native-web/{row.pptx_sha256}/{POLICY.replace('/', '-')}/view.json"
    path = storage.path(key)
    lock_dir = settings.data_root / "tmp" / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(str(lock_dir / f"native-web-{row.pptx_sha256}.lock"), timeout=3):
            if path.is_file():
                result = json.loads(path.read_bytes())
                if result.get("sourceSha256") != row.pptx_sha256 or result.get("policy") != POLICY:
                    raise AppError(409, "web_view_changed", "网页画布缓存与当前 PPTX 不一致")
                return result
            payload = revision_bytes(row, settings)
            previous_path = next((candidate for policy in (PREVIOUS_POLICY, "browser-native/2") if (candidate := storage.path(f"data/native-web/{row.pptx_sha256}/{policy.replace('/', '-')}/view.json")).is_file()), None)
            if previous_path is not None:
                previous = json.loads(previous_path.read_bytes())
                if previous.get("sourceSha256") != row.pptx_sha256 or previous.get("policy") not in {PREVIOUS_POLICY, "browser-native/2"}:
                    raise AppError(409, "web_view_changed", "已有网页画布缓存与当前 PPTX 不一致")
                result = _upgrade_view(previous, payload, settings)
            else:
                result = _build_view(payload, settings)
            storage.publish(key, json.dumps(result, ensure_ascii=False).encode())
            return result
    except Timeout as error:
        raise AppError(503, "web_view_pending", "此修订的网页画布正在准备，请稍后重新载入") from error


def public_view(row, document, settings):
    view = copy.deepcopy(web_view(row, settings))
    base = f"/api/native/decks/{document.docId}/revisions/{document.revision}"
    titles = (document.metadata.get("outline") or {}).get("pages", []) if document.semanticStatus == "generated" else []
    for index, page in enumerate(view["pages"]):
        page["backgroundUrl"] = f"{base}/background/{index + 1}"
        page.pop("backgroundKey", None)
        page["title"] = titles[index]["title"] if index < len(titles) else next((obj["text"].splitlines()[0] for obj in page["objects"] if obj["kind"] == "text" and obj["text"].strip()), page["title"])
        if document.semanticStatus != "generated":
            candidates = [obj for obj in page["objects"] if obj["kind"] == "text" and obj["text"].strip()]
            title = max(candidates, key=lambda obj: float(obj.get("style", {}).get("fontSize", "0px").removesuffix("px")), default=None)
            if title:
                page["title"] = title["text"].splitlines()[0]
        for obj in page["objects"]:
            if obj.get("mediaSha256"):
                obj["imageUrl"] = f"{base}/media/{obj.pop('mediaSha256')}"
            if obj.get("posterSha256"):
                obj["posterUrl"] = f"{base}/media/{obj.pop('posterSha256')}"
            if obj.get("mediaFileSha256"):
                obj["mediaUrl"] = f"{base}/playable/{obj.pop('mediaFileSha256')}"
                obj.pop("mediaFileKey", None)
    return {"deck": document, "aspect": view["aspect"], "pages": view["pages"]}
