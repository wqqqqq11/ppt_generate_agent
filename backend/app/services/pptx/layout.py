"""Measure filled native regions in the document renderer's PDF coordinates."""

import unicodedata

from app.core.errors import AppError

LAYOUT_POLICY = "native-region-layout/1"
EMU_PER_POINT = 12700
TOLERANCE_PT = 1.5


def normalized(text):
    return "".join(char for char in unicodedata.normalize("NFKC", text) if not char.isspace())


def bounds(frame):
    return [frame["x"] / EMU_PER_POINT, frame["y"] / EMU_PER_POINT, (frame["x"] + frame["w"]) / EMU_PER_POINT, (frame["y"] + frame["h"]) / EMU_PER_POINT]


def _union(boxes):
    return [min(box[0] for box in boxes), min(box[1] for box in boxes), max(box[2] for box in boxes), max(box[3] for box in boxes)]


def _intersects(first, second):
    return min(first[2], second[2]) > max(first[0], second[0]) and min(first[3], second[3]) > max(first[1], second[1])


def _text_boxes(page, regions, issues=None):
    text, characters = [], []
    for char in page.chars:
        for letter in normalized(char.get("text", "")):
            text.append(letter)
            characters.append(char)
    rendered = "".join(text)
    occupied, measured = set(), {}
    for region in regions:
        if region["kind"] != "text":
            continue
        expected = region["boundsPt"]
        selected, complete = [], True
        for paragraph in region["texts"]:
            needle = normalized(paragraph)
            if not needle:
                continue
            candidates, start = [], 0
            while (start := rendered.find(needle, start)) >= 0:
                stop = start + len(needle)
                if not occupied.intersection(range(start, stop)):
                    chars = characters[start:stop]
                    box = _union([[char["x0"], char["top"], char["x1"], char["bottom"]] for char in chars])
                    distance = abs((box[0] + box[2]) - (expected[0] + expected[2])) + abs((box[1] + box[3]) - (expected[1] + expected[3]))
                    candidates.append((distance, start, stop, chars))
                start += 1
            if not candidates:
                error = AppError(422, "native_text_unmeasurable", f"无法在原生渲染中完整定位「{region['purpose']}」的文字", slotId=region["slotId"], text=paragraph, measurement="native-pdf-glyphs")
                if issues is None:
                    raise error
                issues.append(error)
                complete = False
                continue
            _, start, stop, chars = min(candidates, key=lambda item: (item[0], item[1]))
            occupied.update(range(start, stop))
            selected.extend(chars)
        # Partial matches cannot certify bounds or overlap for this region.
        measured[region["slotId"]] = [[char["x0"], char["top"], char["x1"], char["bottom"]] for char in selected] if complete else []
    return measured


def _estimated_line_count(glyphs):
    """Diagnostic hint only: mixed font sizes can have different glyph tops."""
    tops = []
    for glyph in sorted(glyphs, key=lambda box: box[1]):
        if not tops or abs(glyph[1] - tops[-1]) > 2:
            tops.append(glyph[1])
    return len(tops)


def validate_page_layout(page, contract, page_index):
    if abs(page.width - contract["widthPt"]) > TOLERANCE_PT or abs(page.height - contract["heightPt"]) > TOLERANCE_PT:
        raise AppError(422, "native_render_canvas", "原生渲染页面尺寸与 PPTX 不一致，未发布预览", pageIndex=page_index)
    issues = []
    measured = _text_boxes(page, contract["regions"], issues)
    reports = []
    for region in contract["regions"]:
        if region["kind"] != "text":
            continue
        glyphs = measured[region["slotId"]]
        if not glyphs:
            continue
        actual, allowed = _union(glyphs), region["boundsPt"]
        # Shapes may deliberately extend beyond the slide; displayed text may not.
        allowed = [max(0, allowed[0]), max(0, allowed[1]), min(page.width, allowed[2]), min(page.height, allowed[3])]
        excess = {"left": max(0, allowed[0] - actual[0]), "top": max(0, allowed[1] - actual[1]), "right": max(0, actual[2] - allowed[2]), "bottom": max(0, actual[3] - allowed[3])}
        details = {"slotId": region["slotId"], "pageIndex": page_index, "measurement": "native-pdf-glyphs", "allowedBoundsPt": allowed, "renderedBoundsPt": actual, "overflowPt": excess, "texts": region["texts"], "lineCountEstimate": _estimated_line_count(glyphs)}
        if any(value > TOLERANCE_PT for value in excess.values()):
            direction_names = {"left": "左侧", "top": "上方", "right": "右侧", "bottom": "下方"}
            directions = "、".join(f"{direction_names[name]} {value:.1f} pt" for name, value in excess.items() if value > TOLERANCE_PT)
            issues.append(AppError(422, "native_text_overflow", f"原生渲染中「{region['purpose']}」文字超出区域：{directions}", **details))
        for separator in contract["separators"]:
            line = separator["boundsPt"]
            middle = (line[1] + line[3]) / 2
            if any(min(glyph[2], line[2]) > max(glyph[0], line[0]) and glyph[1] + (glyph[3] - glyph[1]) * .2 < middle < glyph[3] - (glyph[3] - glyph[1]) * .15 for glyph in glyphs):
                issues.append(AppError(422, "native_text_overlap", f"原生渲染中「{region['purpose']}」文字与固定分隔线相交", obstacle=separator, **details))
        reports.append({"slotId": region["slotId"], "renderedBoundsPt": actual, "allowedBoundsPt": allowed, "lineCountEstimate": details["lineCountEstimate"], "overflowPt": excess})
    text_regions = [region for region in contract["regions"] if region["kind"] == "text" and measured[region["slotId"]]]
    for index, region in enumerate(text_regions):
        first_glyphs = measured[region["slotId"]]
        for other in text_regions[index + 1:]:
            second_glyphs = measured[other["slotId"]]
            if not _intersects(_union(first_glyphs), _union(second_glyphs)):
                continue
            if any(_intersects([glyph[0] + .5, glyph[1] + 1, glyph[2] - .5, glyph[3] - 1], other_glyph) for glyph in first_glyphs for other_glyph in second_glyphs):
                issues.append(AppError(422, "native_text_overlap", f"原生渲染中「{region['purpose']}」与「{other['purpose']}」文字重叠", pageIndex=page_index, slotId=region["slotId"], affectedRegionId=other["slotId"], renderedBoundsPt=_union(first_glyphs), obstacleBoundsPt=_union(second_glyphs), measurement="native-pdf-glyphs"))
    used_images = set()
    for region in (region for region in contract["regions"] if region["kind"] == "image"):
        expected = region["boundsPt"]
        candidates = []
        for index, image in enumerate(page.images):
            if index not in used_images:
                box = [image["x0"], image["top"], image["x1"], image["bottom"]]
                candidates.append((sum(abs(a - b) for a, b in zip(box, expected, strict=True)), index, box))
        if not candidates:
            issues.append(AppError(422, "native_image_render", "教材图片未出现在原生渲染中", pageIndex=page_index, slotId=region["slotId"]))
            continue
        _, index, actual = min(candidates)
        used_images.add(index)
        if any(abs(a - b) > TOLERANCE_PT for a, b in zip(actual, expected, strict=True)):
            issues.append(AppError(422, "native_image_render", "教材图片渲染尺寸或位置与原生区域不一致，未发布变形预览", pageIndex=page_index, slotId=region["slotId"], expectedBoundsPt=expected, renderedBoundsPt=actual))
    if issues:
        first = issues[0]
        details = {**first.details, "pageIndex": page_index,
            "layoutIssues": [{"code": issue.code, "message": issue.message, "details": {**issue.details, "pageIndex": page_index}} for issue in issues],
            "layoutMeasurements": reports,
        }
        raise AppError(first.status, first.code, first.message, **details)
    return {"policy": LAYOUT_POLICY, "textRegions": reports, "imageRegions": len(used_images), "checks": {"textBounds": "passed", "dynamicTextOverlap": "passed", "nativeSeparators": "passed", "imageGeometry": "passed"}}
