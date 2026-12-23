"""Patch text, pictures and geometry without changing original object identity."""

import copy
import posixpath

from lxml import etree as ET

from app.core.errors import AppError
from app.core.identifiers import digest, new_id
from app.services.pptx.package import NS, encoded, first, rels_name, resolve, xml, xpath
from app.services.pptx.rich_text import write_rich_paragraph


def replace_paragraph(paragraph, text, run_index=None, fragments=None):
    runs = xpath(paragraph, "./a:r")
    if run_index is not None:
        if "\n" in text:
            raise AppError(422, "native_run_structure", "片段填充不能改变原生文字片段结构")
        first(runs[run_index], "./a:t").text = text
        return
    if write_rich_paragraph(paragraph, text, fragments):
        return
    original = runs[0] if runs else None
    for child in list(paragraph):
        if ET.QName(child).localname in {"r", "br", "fld"}:
            paragraph.remove(child)
    end = first(paragraph, "./a:endParaRPr")
    insert_at = list(paragraph).index(end) if end is not None else len(paragraph)
    for index, line in enumerate(text.split("\n")):
        if index:
            paragraph.insert(insert_at, ET.Element(f"{{{NS['a']}}}br"))
            insert_at += 1
        run = copy.deepcopy(original) if original is not None else ET.Element(f"{{{NS['a']}}}r")
        node = first(run, "./a:t")
        if node is None:
            node = ET.SubElement(run, f"{{{NS['a']}}}t")
        node.text = line
        node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        paragraph.insert(insert_at, run)
        insert_at += 1


def replace_text(shape, slot, items, formatting=None):
    body = first(shape, "./p:txBody")
    if formatting is not None and len(formatting.paragraphs) != len(items):
        raise AppError(422, "native_rich_text_structure", "格式段落数量与填写文字不一致")
    if slot is None or slot.kind == "text":
        properties = first(body, "./a:bodyPr")
        if properties is None:
            properties = ET.Element(f"{{{NS['a']}}}bodyPr")
            body.insert(0, properties)
        for fit in xpath(properties, "./a:noAutofit | ./a:normAutofit | ./a:spAutoFit"):
            properties.remove(fit)
        # Keep the source geometry/font sizes; never let new text expand the
        # shape or silently shrink itself to obtain a successful result.
        warp = first(properties, "./a:prstTxWarp")
        properties.insert(list(properties).index(warp) + 1 if warp is not None else 0, ET.Element(f"{{{NS['a']}}}noAutofit"))
    paragraphs = xpath(body, "./a:p")
    if slot is not None and slot.target.paragraph is not None:
        paragraph = paragraphs[slot.target.paragraph]
        replace_paragraph(paragraph, items[0] if items else "", slot.target.run, formatting.paragraphs[0] if formatting is not None and items else None)
        return
    if not items:
        for p in paragraphs:
            replace_paragraph(p, "")
        return
    if len(items) != len(paragraphs):
        if slot is None or not slot.allowParagraphChange:
            raise AppError(422, "native_paragraph_structure", "拒绝改变未获授权的原生段落结构")
        prototype = copy.deepcopy(paragraphs[slot.inheritParagraph])
        for p in paragraphs:
            body.remove(p)
        paragraphs = [copy.deepcopy(prototype) for _ in items]
        for p in paragraphs:
            body.append(p)
    for index, (p, text) in enumerate(zip(paragraphs, items, strict=True)):
        replace_paragraph(p, text, fragments=formatting.paragraphs[index] if formatting is not None else None)


def write_image(package, part, shape, data):
    media = f"ppt/media/web-{digest(data)}.png"
    package.parts[media] = data
    rels = package.relationships(part)
    rid = "rIdWeb" + new_id()
    ET.SubElement(rels, f"{{{NS['rel']}}}Relationship", Id=rid, Type=NS["r"] + "/image", Target=posixpath.relpath(media, posixpath.dirname(part)))
    package.parts[rels_name(part)] = encoded(rels)
    fill = image_fill(shape)
    if fill is None:
        raise AppError(422, "web_image_unsupported", "图片对象缺少原生填充结构")
    for child in list(fill):
        fill.remove(child)
    fill.set("dpi", "0")
    ET.SubElement(fill, f"{{{NS['a']}}}blip", {f"{{{NS['r']}}}embed": rid})
    ET.SubElement(ET.SubElement(fill, f"{{{NS['a']}}}stretch"), f"{{{NS['a']}}}fillRect")
    types = package.root("[Content_Types].xml")
    if not any(item.get("Extension") == "png" for item in types):
        ET.SubElement(types, f"{{{NS['ct']}}}Default", Extension="png", ContentType="image/png")
        package.parts["[Content_Types].xml"] = encoded(types)


def image_fill(shape):
    return first(shape, "./p:blipFill | ./p:spPr/a:blipFill")


def read_image(package, part, shape):
    fill = image_fill(shape)
    blip = first(fill, "./a:blip")
    if blip is None:
        raise AppError(422, "web_image_unsupported", "此对象不包含可编辑的独立图片")
    transforms = any(ET.QName(child).localname != "extLst" for child in blip)
    extensions = any(ET.QName(node).localname not in {"extLst", "ext", "useLocalDpi"} for node in xpath(blip, "./a:extLst//*"))
    if transforms or extensions or first(fill, "./a:tile") is not None:
        raise AppError(422, "web_image_unsupported", "此图片包含滤镜、扩展资源或平铺，保留原生对象")
    rid = blip.get(f"{{{NS['r']}}}embed")
    relation = next((r for r in package.relationships(part) if r.get("Id") == rid and r.get("TargetMode") != "External"), None)
    if relation is None:
        raise AppError(422, "web_image_unsupported", "图片资源关系不存在")
    data = package.parts[resolve(part, relation.get("Target"))]
    crop = first(fill, "./a:srcRect")
    values = {side: int(crop.get(side, "0")) / 100000 if crop is not None else 0 for side in ("l", "t", "r", "b")}
    if min(values.values()) < 0 or values["l"] + values["r"] >= 1 or values["t"] + values["b"] >= 1:
        raise AppError(422, "web_image_unsupported", "此图片使用浏览器暂不支持的扩展裁剪")
    return data, {"x": values["l"], "y": values["t"], "w": 1 - values["l"] - values["r"], "h": 1 - values["t"] - values["b"]}


def set_frame(shape, frame, width, height):
    if min(frame.x, frame.y) < 0 or frame.x + frame.w > 100.001 or frame.y + frame.h > 100.001:
        raise AppError(422, "web_frame", "对象位置和尺寸必须位于当前幻灯片范围内")
    transform = first(shape, "./p:spPr/a:xfrm")
    if transform is None:
        transform = ET.Element(f"{{{NS['a']}}}xfrm")
        first(shape, "./p:spPr").insert(0, transform)
    for tag, values in (("off", {"x": round(frame.x / 100 * width), "y": round(frame.y / 100 * height)}), ("ext", {"cx": max(1, round(frame.w / 100 * width)), "cy": max(1, round(frame.h / 100 * height))})):
        node = first(transform, "./a:" + tag)
        if node is None:
            node = ET.SubElement(transform, f"{{{NS['a']}}}{tag}")
        for key, value in values.items():
            node.set(key, str(value))


def new_shape(tree, object_id, kind, page_width):
    shape = ET.SubElement(tree, f"{{{NS['p']}}}{'sp' if kind == 'text' else 'pic'}")
    extension = first(tree, "./p:extLst")
    if extension is not None:
        tree.remove(shape)
        tree.insert(list(tree).index(extension), shape)
    props = ET.SubElement(shape, f"{{{NS['p']}}}{'nvSpPr' if kind == 'text' else 'nvPicPr'}")
    ET.SubElement(props, f"{{{NS['p']}}}cNvPr", id=object_id, name="网页新增" + ("文字" if kind == "text" else "图片"))
    identity = ET.SubElement(props, f"{{{NS['p']}}}{'cNvSpPr' if kind == 'text' else 'cNvPicPr'}")
    if kind == "text":
        identity.set("txBox", "1")
    ET.SubElement(props, f"{{{NS['p']}}}nvPr")
    if kind == "image":
        ET.SubElement(shape, f"{{{NS['p']}}}blipFill")
    properties = ET.SubElement(shape, f"{{{NS['p']}}}spPr")
    ET.SubElement(ET.SubElement(properties, f"{{{NS['a']}}}prstGeom", prst="rect"), f"{{{NS['a']}}}avLst")
    if kind == "text":
        ET.SubElement(properties, f"{{{NS['a']}}}noFill")
        body = ET.SubElement(shape, f"{{{NS['p']}}}txBody")
        ET.SubElement(body, f"{{{NS['a']}}}bodyPr", wrap="square", lIns="0", rIns="0", tIns="0", bIns="0")
        ET.SubElement(body, f"{{{NS['a']}}}lstStyle")
        paragraph = ET.SubElement(body, f"{{{NS['a']}}}p")
        ET.SubElement(ET.SubElement(ET.SubElement(paragraph, f"{{{NS['a']}}}pPr", algn="l"), f"{{{NS['a']}}}lnSpc"), f"{{{NS['a']}}}spcPct", val="125000")
        run = ET.SubElement(paragraph, f"{{{NS['a']}}}r")
        style = ET.SubElement(run, f"{{{NS['a']}}}rPr", sz=str(max(100, round(32 / 1280 * page_width / 12700 * 100))))
        ET.SubElement(ET.SubElement(style, f"{{{NS['a']}}}solidFill"), f"{{{NS['a']}}}srgbClr", val="243746")
        ET.SubElement(run, f"{{{NS['a']}}}t").text = ""
    return shape


def _release_replaced_image_relationships(package, slide_part, shape, previous_ids):
    root = shape.getroottree().getroot()
    if not previous_ids or root.tag != f"{{{NS['p']}}}sld":
        return
    # A relationship may be shared by another picture, background, extension
    # or animation. Only release image relationships no longer referenced by
    # any attribute in this slide's relationship namespace.
    used = {value for node in root.iter() for key, value in node.attrib.items() if key.startswith("{" + NS["r"] + "}")}
    rels = package.relationships(slide_part)
    removed = False
    for relation in list(rels):
        if relation.get("Id") in previous_ids - used and relation.get("Type", "").endswith("/image"):
            rels.remove(relation)
            removed = True
    if removed:
        package.parts[rels_name(slide_part)] = encoded(rels)


def write_bound_picture(package, slide_part, shape, operation, payload, *, frame=None, description=""):
    previous_ids = {value for fill in xpath(shape, "./p:blipFill | ./p:spPr/a:blipFill") for node in fill.iter() for key, value in node.attrib.items() if key.startswith("{" + NS["r"] + "}")}
    # Content-addressed media can be reused safely: every edit creates new
    # immutable bytes and each slide owns its relationship to those bytes.
    media = f"ppt/media/native-{digest(payload)}.png"
    package.parts[media] = payload
    rels = package.relationships(slide_part)
    rel_id = "rIdNative" + new_id()
    ET.SubElement(rels, f"{{{NS['rel']}}}Relationship", Id=rel_id, Type=NS["r"] + "/image", Target=posixpath.relpath(media, posixpath.dirname(slide_part)))
    package.parts[rels_name(slide_part)] = encoded(rels)
    image_fill = operation == "fill-image"
    if image_fill:
        replace_text(shape, None, [])
        properties = first(shape, "./p:spPr")
        if properties is None:
            raise AppError(422, "native_image_region", "原生插图区域缺少形状属性")
        for child in xpath(properties, "./a:noFill | ./a:solidFill | ./a:gradFill | ./a:blipFill | ./a:pattFill | ./a:grpFill"):
            properties.remove(child)
        fill = ET.Element(f"{{{NS['a']}}}blipFill", dpi="0", rotWithShape="1")
        position = next((i for i, child in enumerate(properties) if ET.QName(child).localname not in {"xfrm", "prstGeom", "custGeom"}), len(properties))
        properties.insert(position, fill)
    else:
        fill = first(shape, "./p:blipFill")
    if fill is None:
        raise AppError(422, "native_image_region", "原生图片缺少填充结构")
    props = first(shape, "./p:nvPicPr/p:cNvPr | ./p:nvSpPr/p:cNvPr")
    if props is not None:
        props.set("descr", description)
        props.attrib.pop("title", None)
    # A replacement must not inherit the old picture's crop, tile, color
    # transforms or renderer-specific fill insets. Object identity is retained.
    for child in list(fill):
        fill.remove(child)
    fill.set("dpi", "0")
    fill.set("rotWithShape", "1")
    ET.SubElement(fill, f"{{{NS['a']}}}blip", {f"{{{NS['r']}}}embed": rel_id})
    ET.SubElement(ET.SubElement(fill, f"{{{NS['a']}}}stretch"), f"{{{NS['a']}}}fillRect")
    xfrm = first(shape, "./p:spPr/a:xfrm")
    if xfrm is None and image_fill and frame:
        xfrm = ET.Element(f"{{{NS['a']}}}xfrm")
        ET.SubElement(xfrm, f"{{{NS['a']}}}off", x=str(frame["x"]), y=str(frame["y"]))
        ET.SubElement(xfrm, f"{{{NS['a']}}}ext", cx=str(frame["w"]), cy=str(frame["h"]))
        first(shape, "./p:spPr").insert(0, xfrm)
    if xfrm is None:
        raise AppError(422, "native_picture_geometry", "原生图片缺少可修改的独立几何")
    if image_fill and frame:
        if first(xfrm, "./a:off") is None:
            xfrm.insert(0, ET.Element(f"{{{NS['a']}}}off", x=str(frame["x"]), y=str(frame["y"])))
        if first(xfrm, "./a:ext") is None:
            ET.SubElement(xfrm, f"{{{NS['a']}}}ext", cx=str(frame["w"]), cy=str(frame["h"]))
    if first(xfrm, "./a:off") is None or first(xfrm, "./a:ext") is None:
        raise AppError(422, "native_picture_geometry", "原生图片缺少位置或尺寸")
    types = xml(package.parts["[Content_Types].xml"])
    if not any(n.get("Extension") == "png" for n in types):
        ET.SubElement(types, f"{{{NS['ct']}}}Default", Extension="png", ContentType="image/png")
        package.parts["[Content_Types].xml"] = encoded(types)
    _release_replaced_image_relationships(package, slide_part, shape, previous_ids)
    return {"mediaPart": media, "mediaSha256": digest(payload), "relationshipId": rel_id}
