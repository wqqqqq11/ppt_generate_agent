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
from app.services.pptx.package import Package, encoded, first, objects, xpath
from app.services.pptx.render import render_native
from app.services.pptx.scan import scan
from app.services.pptx.transitions import browser_transition

logger = logging.getLogger("ppt_agent.native_web")
POLICY = "browser-native/3"
PREVIOUS_POLICY = "browser-native/2"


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
        for obj in slide["objects"]:
            shape = by_id[obj["id"]]
            frame = obj["frame"]
            if obj["hidden"] or not frame or not frame["w"] or not frame["h"]:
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
        package.parts[part] = encoded(root)
        pages.append(page)
    background = render_native(package.bytes(), settings, len(pages))
    for index, page in enumerate(pages):
        page["backgroundKey"] = background["pageKeys"][index]
    return {"policy": POLICY, "sourceSha256": digest(payload), "aspect": scanned["widthEmu"] / scanned["heightEmu"], "pages": pages}


def _upgrade_view(previous, payload, settings):
    """Reuse existing canvas/background assets; only derive new playback metadata."""
    slides = Package(payload, settings).slides()
    if [page.get("id") for page in previous.get("pages", [])] != [slide[0] for slide in slides]:
        raise AppError(409, "web_view_changed", "已有网页画布的页序与原生修订不一致")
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
            previous_path = storage.path(f"data/native-web/{row.pptx_sha256}/{PREVIOUS_POLICY.replace('/', '-')}/view.json")
            if previous_path.is_file():
                previous = json.loads(previous_path.read_bytes())
                if previous.get("sourceSha256") != row.pptx_sha256 or previous.get("policy") != PREVIOUS_POLICY:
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
    return {"deck": document, "aspect": view["aspect"], "pages": view["pages"]}
