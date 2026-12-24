"""Scan objective native file facts while preserving original identifiers."""

import re

from lxml import etree as ET

from app.core.errors import AppError
from app.core.identifiers import digest
from app.services.pptx.animations import animations
from app.services.pptx.package import EMU, NS, Package, first, objects, placeholder, rels_name, resolve, xml, xpath
from app.services.pptx.styles import effective_style, geometry, inherited_shapes, uniform_runs
from app.services.pptx.rich_text import paragraph_text, rich_text_description
from app.services.pptx.media import is_media_action, scan_media, unsupported_links

SCAN_VERSION = "native-object-scan/3"


def _scan(payload, settings):
    package = Package(payload, settings)
    size = first(package.presentation, "./p:sldSz")
    if size is None:
        raise AppError(422, "pptx_canvas", "PPTX 缺少页面尺寸")
    result = {"scannerVersion": SCAN_VERSION, "sourceSha256": digest(payload), "widthEmu": int(size.get("cx")), "heightEmu": int(size.get("cy")), "slides": [], "warnings": []}
    if not 0 < result["widthEmu"] <= 200 * EMU or not 0 < result["heightEmu"] <= 200 * EMU:
        raise AppError(422, "pptx_canvas", "原生页面尺寸无效或超过处理上限")
    total_objects = 0
    for slide_id, index, part, root in package.slides():
        slide = {"slideId": slide_id, "pageNumber": index, "part": part, "sha256": digest(package.parts[part]), "hidden": root.get("show") == "0", "objects": [], "notes": "", "limitations": []}
        transition = first(root, "./p:transition")
        slide["transition"] = {"attributes": dict(transition.attrib), "effects": [ET.QName(child).localname for child in transition]} if transition is not None else {}
        if xpath(package.presentation, "./p:custShowLst | ./p:extLst//*[local-name()='sectionLst']"):
            slide["limitations"].append("自定义放映或分节引用暂不支持复制，请先在源文件中处理")
        dependencies, pending = {}, [part]
        while pending:
            dependency = pending.pop()
            if dependency in dependencies:
                continue
            dependencies[dependency] = digest(package.parts[dependency])
            rel_key = rels_name(dependency)
            if rel_key in package.parts:
                dependencies[rel_key] = digest(package.parts[rel_key])
            for relation in package.relationships(dependency):
                if relation.get("TargetMode") != "External":
                    linked_part = resolve(dependency, relation.get("Target"))
                    if relation.get("Type", "").endswith("/slide") and not (dependency.startswith("ppt/notesSlides/") and linked_part == part):
                        slide["limitations"].append("原型依赖中包含跨页引用，不能安全复制为独立原型")
                    pending.append(linked_part)
        slide["dependencySha256"] = digest("\n".join(f"{k}:{v}" for k, v in sorted(dependencies.items())).encode())
        slide["inheritedText"] = []
        layout = package.linked(part, "slideLayout")
        master = package.linked(layout, "slideMaster") if layout else None
        for inherited_part in (layout, master):
            if inherited_part:
                for inherited in objects(package.root(inherited_part)).values():
                    if placeholder(inherited) is None:
                        text = " ".join(xpath(inherited, ".//a:t/text()"))
                        if text.strip():
                            slide["inheritedText"].append(text)
        notes = package.linked(part, "notesSlide")
        if notes:
            slide["notes"] = "\n".join(xpath(xml(package.parts[notes]), ".//a:t/text()"))
        for rel in package.relationships(part):
            if rel.get("Type", "").endswith(("/slide", "/oleObject", "/control")):
                slide["limitations"].append("页面跳转、OLE 或控件关系不能作为可复用动态原型")
        slide_objects = objects(root)
        allowed_actions = {node for shape in slide_objects.values() for node in xpath(shape, "./*/p:cNvPr/a:hlinkClick") if is_media_action(node, shape)}
        if xpath(root, ".//p:oleObj | .//p:controls") or any(node not in allowed_actions for node in xpath(root, ".//a:hlinkClick[@action]")):
            slide["limitations"].append("页面包含需人工处理的动作或嵌入控件")
        total_objects += len(slide_objects)
        if len(slide_objects) > 1000 or total_objects > 20000:
            raise AppError(422, "pptx_object_limit", "模板对象数量超过处理上限（每页 1000 个，总计 20000 个）")
        for animation_target in xpath(root, ".//p:timing//p:spTgt | .//p:timing/p:bldLst/*[@spid]"):
            if animation_target.get("spid") not in slide_objects:
                slide["limitations"].append("原生动画含无法定位的对象目标，请在源文件中修复")
        for object_id, obj in slide_objects.items():
            props = first(obj, "./*/p:cNvPr")
            body = first(obj, "./p:txBody")
            table = first(obj, "./a:graphic/a:graphicData/a:tbl")
            frame = geometry(package, part, obj)
            try:
                media_info = scan_media(package, part, root, obj, object_id, frame)
            except AppError as error:
                error.details.update(pageNumber=index, objectName=props.get("name", "对象"))
                raise
            media = media_info is not None
            kind = media_info["kind"] if media else "text" if body is not None else "image" if ET.QName(obj).localname == "pic" else "table" if table is not None else "fixed"
            grouped = any(ET.QName(p).localname == "grpSp" for p in obj.iterancestors())
            paragraphs = xpath(body, "./a:p") if body is not None else []
            styles = [effective_style(package, part, obj, p, first(p, "./a:r")) for p in paragraphs]
            run_styles = [[effective_style(package, part, obj, p, r) for r in xpath(p, "./a:r")] for p in paragraphs]
            flags = []
            if grouped:
                flags.append("组合内对象暂不支持动态修改")
            unsafe_links = unsupported_links(obj)
            if xpath(obj, ".//a:fld | .//a:buBlip") or unsafe_links:
                flags.append("字段、图片项目符号或超链接文字暂不支持动态修改")
            if any(not uniform_runs(p) for p in paragraphs):
                flags.append("混合格式文字保留原生片段样式，生成时须明确分配片段内容")
            body_attributes, autofit, warp, font_scale, line_reduction = {}, None, None, 100000, 0
            for inherited in reversed(inherited_shapes(package, part, obj)):
                body_props = first(inherited, "./p:txBody/a:bodyPr")
                if body_props is not None:
                    body_attributes.update(body_props.attrib)
                    fit = first(body_props, "./a:noAutofit | ./a:normAutofit | ./a:spAutoFit")
                    if fit is not None:
                        autofit = ET.QName(fit).localname
                        font_scale = int(fit.get("fontScale", "100000"))
                        line_reduction = int(fit.get("lnSpcReduction", "0"))
                    warp_node = first(body_props, "./a:prstTxWarp")
                    if warp_node is not None:
                        warp = warp_node.get("prst")
            freeze_autofit = autofit in {"normAutofit", "spAutoFit"} and font_scale == 100000 and line_reduction == 0
            unsupported_text = body_attributes.get("vert", "horz") != "horz" or int(body_attributes.get("numCol", "1")) != 1 or (autofit == "normAutofit" and not freeze_autofit) or warp not in {None, "textNoShape"}
            if unsupported_text:
                flags.append("竖排、多栏、变形或已缩字的区域暂不支持安全自动填充")
            unsupported_image = kind == "image" and (first(obj, "./p:blipFill/a:blip") is None or first(obj, "./p:spPr/a:xfrm/a:ext") is None or bool(xpath(obj, "./p:blipFill/a:blip/a:extLst//*[@r:embed or @r:link]")))
            if unsupported_image:
                flags.append("此图片缺少独立引用/几何，或含独立矢量资源扩展，暂不支持动态换图")
            inherited_animations = []
            for inherited in inherited_shapes(package, part, obj)[1:]:
                inherited_props = first(inherited, "./*/p:cNvPr")
                if inherited_props is not None:
                    for animation in animations(inherited.getroottree().getroot(), inherited_props.get("id")):
                        inherited_animations.append({**animation, "inheritedObjectId": inherited_props.get("id"), "inheritedFrom": ET.QName(inherited.getroottree().getroot()).localname})
            if inherited_animations:
                flags.append("此对象继承母版或版式动画，暂不支持动态修改；请在源页面显式配置动画后导入")
            if frame is None or frame["rotation"]:
                flags.append("缺少几何或带旋转的对象暂不支持动态修改")
            hidden = props.get("hidden") in {"1", "true"}
            slide["objects"].append({"id": object_id, "name": props.get("name", "对象"), "kind": kind, "nativeType": ET.QName(obj).localname, "media": media, "placeholder": placeholder(obj), "description": props.get("descr", ""), "freezeAutoFit": freeze_autofit if kind == "text" else False, "sha256": digest(ET.tostring(obj, method="c14n")), "text": "\n".join("".join(xpath(p, ".//a:t/text()")) for p in paragraphs), "paragraphs": ["".join(xpath(p, ".//a:t/text()")) for p in paragraphs], "runCounts": [len(xpath(p, "./a:r")) for p in paragraphs], "uniformRuns": [uniform_runs(p) for p in paragraphs], "styles": styles, "runStyles": run_styles, "runTexts": [["".join(xpath(r, "./a:t/text()")) for r in xpath(p, "./a:r")] for p in paragraphs], "frame": frame, "grouped": grouped, "hidden": hidden, "animations": animations(root, object_id) + inherited_animations, "dynamicSupported": kind in {"text", "image"} and not grouped and not inherited_animations and not unsupported_text and not unsupported_image and frame is not None and not frame["rotation"] and frame["w"] > 0 and frame["h"] > 0 and not xpath(obj, ".//a:fld | .//a:buBlip | .//a:hlinkClick | .//a:hlinkMouseOver"), "limitations": flags, "cells": [["\n".join(xpath(cell, ".//a:t/text()")) for cell in xpath(row, "./a:tc")] for row in xpath(table, "./a:tr")] if table is not None else None})
            if media:
                slide["objects"][-1].update(
                    mediaInfo=media_info,
                    mediaReplacementSupported=ET.QName(obj).localname == "pic" and body is None and not grouped and not inherited_animations and not unsafe_links and frame is not None and not frame["rotation"] and frame["w"] > 0 and frame["h"] > 0,
                )
        shape_by_id = objects(root)
        for observed in slide["objects"]:
            shape = shape_by_id[observed["id"]]
            paragraphs = xpath(shape, "./p:txBody/a:p")
            observed["paragraphs"] = [paragraph_text(paragraph) for paragraph in paragraphs]
            observed["text"] = "\n".join(observed["paragraphs"])
            rich = rich_text_description(paragraphs, observed["runStyles"])
            if rich:
                observed["richText"] = rich
            observed["groupIds"] = [first(parent, "./p:nvGrpSpPr/p:cNvPr").get("id") for parent in reversed(list(shape.iterancestors())) if ET.QName(parent).localname == "grpSp" and first(parent, "./p:nvGrpSpPr/p:cNvPr") is not None]
            observed["exampleImages"] = []
            for blip in xpath(shape, "./p:blipFill/a:blip | ./p:spPr/a:blipFill/a:blip"):
                rid = blip.get(f"{{{NS['r']}}}embed")
                relation = next((rel for rel in package.relationships(part) if rel.get("Id") == rid and rel.get("TargetMode") != "External"), None)
                if relation is not None:
                    media_part = resolve(part, relation.get("Target"))
                    observed["exampleImages"].append({"relationshipId": rid, "part": media_part, "sha256": digest(package.parts[media_part])})
            preset = first(shape, "./p:spPr/a:prstGeom")
            observed["imagePrompt"] = bool(re.fullmatch(r"(?:单击|点击|请)?\s*(?:此处)?\s*(?:插入|添加|放置|替换)\s*(?:教材)?(?:图片|配图|照片)|(?:图片|配图)(?:占位|位置|区域)|click\s+(?:here\s+)?to\s+(?:add|insert)\s+(?:an?\s+)?(?:image|picture|photo)|(?:image|picture|photo)\s+placeholder", observed["text"].strip(), re.I))
            observed["imageRegionSupported"] = observed["kind"] == "text" and observed["nativeType"] == "sp" and observed["dynamicSupported"] and not observed["hidden"] and first(shape, "./p:spPr") is not None and not xpath(shape, "./p:spPr/a:custGeom") and (preset is None or preset.get("prst") in {"rect", "roundRect"}) and all(animation["scope"] == "object" for animation in observed["animations"])
        slide["limitations"] = list(dict.fromkeys(slide["limitations"]))
        result["slides"].append(slide)
    return result


def scan(payload, settings):
    try:
        return _scan(payload, settings)
    except (ValueError, TypeError, KeyError, OverflowError, ET.XMLSyntaxError) as error:
        raise AppError(422, "pptx_scan_failed", "原生 PPTX 结构或属性无效，无法安全解析", errorType=type(error).__name__) from error
