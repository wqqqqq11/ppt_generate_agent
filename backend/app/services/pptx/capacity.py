"""Estimate capacity from effective native text styles and geometry."""

import math

from app.core.errors import AppError
from app.services.pptx.package import EMU


def capacity(obj, slot):
    if slot.kind in {"image", "audio", "video"}:
        return {"unitsPerLine": 0, "lines": 0, "maxItems": 1}
    index = slot.target.paragraph if slot.target.paragraph is not None else slot.inheritParagraph
    if index >= len(obj["styles"]):
        raise AppError(422, "native_style", "指定的格式继承段落不存在", slotId=slot.id)
    style, frame = dict(obj["styles"][index]), obj["frame"]
    rich_text = obj.get("richText", [])
    if rich_text and slot.target.run is None:
        paragraphs = [slot.target.paragraph] if slot.target.paragraph is not None else range(len(obj["styles"]))
        selected_styles = [run for paragraph in paragraphs for run in obj["runStyles"][paragraph]]
        for key in ("fontSizePt", "lineHeightPt"):
            values = [run.get(key) for run in selected_styles]
            if not values or any(value is None or value <= 0 for value in values):
                raise AppError(422, "native_style", "混合格式片段的字号或行高无法解析", slotId=slot.id)
            style[key] = max(values)
    if slot.target.paragraph is None and not slot.allowParagraphChange:
        for key in ("fontSizePt", "lineHeightPt", "paragraphAfterPt"):
            candidates = [p[key] for p in obj["styles"] if p[key] is not None]
            if len(candidates) != len(obj["styles"]):
                raise AppError(422, "native_style", "部分原生段落的有效样式无法解析", slotId=slot.id)
            style[key] = max(style[key] or 0, max(candidates))
    if slot.target.run is not None and slot.target.paragraph is not None:
        try:
            style = dict(obj["runStyles"][slot.target.paragraph][slot.target.run])
            run_heights = [s["lineHeightPt"] for s in obj["runStyles"][slot.target.paragraph] if s["lineHeightPt"]]
            if run_heights:
                style["lineHeightPt"] = max(run_heights)
        except IndexError as error:
            raise AppError(422, "native_style", "目标文字片段不存在", slotId=slot.id) from error
    if not style["fontSizePt"] or not style["lineHeightPt"] or style["fontSizePt"] <= 0 or style["lineHeightPt"] <= 0 or frame is None:
        raise AppError(422, "native_style", "无法解析原生对象的有效字号、行距或几何", slotId=slot.id)
    margins = style["marginsEmu"]
    width_pt = (frame["w"] - margins["lIns"] - margins["rIns"] - max(0, style["paragraphMarginsEmu"]["marL"]) - max(0, style["paragraphMarginsEmu"]["marR"]) - max(0, style["paragraphMarginsEmu"]["indent"])) * 72 / EMU
    height_pt = (frame["h"] - margins["tIns"] - margins["bIns"]) * 72 / EMU
    reserved_units = 0
    if slot.target.paragraph is not None:
        for paragraph_index, existing in enumerate(obj["paragraphs"]):
            if paragraph_index == slot.target.paragraph:
                continue
            other_style = obj["styles"][paragraph_index]
            if not other_style["fontSizePt"] or not other_style["lineHeightPt"]:
                raise AppError(422, "native_style", "未绑定段落的样式无法解析，无法计算剩余容量", slotId=slot.id)
            other_width = max(1, width_pt / other_style["fontSizePt"])
            height_pt -= max(1, math.ceil(text_units(existing) / other_width)) * other_style["lineHeightPt"] + other_style["paragraphAfterPt"]
        if slot.target.run is not None:
            for index, value in enumerate(obj["runTexts"][slot.target.paragraph]):
                if index == slot.target.run:
                    continue
                other_size = obj["runStyles"][slot.target.paragraph][index]["fontSizePt"]
                if not other_size:
                    raise AppError(422, "native_style", "未绑定文字片段的字号无法解析", slotId=slot.id)
                reserved_units += text_units(value) * other_size / style["fontSizePt"]
    units_per_line = max(0, width_pt / style["fontSizePt"])
    lines = max(0, math.floor(height_pt / style["lineHeightPt"]))
    result = {"unitsPerLine": units_per_line, "lines": lines, "reservedUnits": reserved_units, "availableUnits": max(0, units_per_line * lines - reserved_units), "fontSizePt": style["fontSizePt"], "lineHeightPt": style["lineHeightPt"], "paragraphAfterPt": style["paragraphAfterPt"], "heightPt": max(0, height_pt), "maxItems": slot.maxItems}
    if rich_text:
        result["richText"] = rich_text
    return result


def text_units(text):
    return sum(1 if ord(c) > 255 else 0.56 if c.isalnum() else 0.35 for c in text)


def text_usage(items, cap):
    if not items:
        return {"fits": True, "requiredLines": 0, "availableLines": cap["lines"], "requiredHeightPt": 0, "availableHeightPt": cap["heightPt"], "excessLines": 0, "excessHeightPt": 0, "linesPerParagraph": [], "textUnits": 0}
    if cap["unitsPerLine"] <= 0:
        return {"fits": False, "requiredLines": None, "availableLines": cap["lines"], "requiredHeightPt": None, "availableHeightPt": cap["heightPt"], "excessLines": None, "excessHeightPt": None, "linesPerParagraph": [], "textUnits": sum(text_units(item) for item in items)}
    paragraph_lines = [sum(max(1, math.ceil((text_units(line) + (cap.get("reservedUnits", 0) if item_index == 0 and line_index == 0 else 0)) / cap["unitsPerLine"])) for line_index, line in enumerate(item.split("\n"))) for item_index, item in enumerate(items)]
    lines = sum(paragraph_lines)
    height = lines * cap["lineHeightPt"] + max(0, len(items) - 1) * cap["paragraphAfterPt"]
    return {"fits": lines <= cap["lines"] and height <= cap["heightPt"], "requiredLines": lines, "availableLines": cap["lines"], "requiredHeightPt": height, "availableHeightPt": cap["heightPt"], "excessLines": max(0, lines - cap["lines"]), "excessHeightPt": max(0, height - cap["heightPt"]), "linesPerParagraph": paragraph_lines, "textUnits": sum(text_units(item) for item in items)}


def fits_text(items, cap):
    return text_usage(items, cap)["fits"]
