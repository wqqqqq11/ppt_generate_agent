"""Bind teaching semantics without assuming any physical slot names or page count."""

import hashlib
import math
import unicodedata

from app.core.errors import AppError
from app.schemas.template import BindingSource


def text_units(text):
    return sum(
        1 if unicodedata.east_asian_width(c) in {"W", "F"} else 0.55 for c in text if c != "\n"
    )


def region_capacity(slot):
    padding = slot.get("padding") or {}
    width = slot["frame"]["w"] - padding.get("left", 0) - padding.get("right", 0)
    height = slot["frame"]["h"] - padding.get("top", 0) - padding.get("bottom", 0)
    em = slot["fontSizePt"] * 4 / 3
    return {
        "unitsPerLine": max(0, width / em),
        "lines": max(0, math.floor(height / (em * slot["lineHeight"]))),
    }


def fits_region(lines, slot):
    capacity = region_capacity(slot)
    width = capacity["unitsPerLine"]
    if not width:
        return False
    used = sum(
        sum(max(1, math.ceil(text_units(part) / width)) for part in line.split("\n"))
        for line in lines
    )
    em = slot["fontSizePt"] * 4 / 3
    after = max(0, len(lines) - 1) * slot.get("paragraphAfterPx", 0)
    return (
        used * em * slot["lineHeight"] + after
        <= slot["frame"]["h"]
        - sum((slot.get("padding") or {}).get(k, 0) for k in ("top", "bottom"))
        + 0.01
    )


def compile_bindings(source, visuals, page_id, catalog, *, blueprint=None):
    if blueprint and (blueprint.templateId != catalog["id"] or blueprint.templateFingerprint != catalog["fingerprint"]):
        raise AppError(409, "page_plan_template_changed", "模板配置已变化，请重新编排页面", pageId=page_id)
    activity = source.activity
    values = {
        "heading": [source.heading],
        "task": [activity.prompt],
        "content": activity.content,
        "support": [activity.responseFrame] if activity.responseFrame else [],
        "answer": activity.answer,
        "image": visuals,
        "imageLabel": [v.label for v, _ in visuals],
        "table": [{"columns": source.columns, "rows": source.rows}] if source.columns else [],
        "formula": [source.formula] if source.formula else [],
    }
    required = {
        (field, i) for field, items in values.items() for i, value in enumerate(items) if value
    }
    candidates, failures = [], []
    for layout_id, plan in catalog["bindings"].items():
        if blueprint and layout_id != blueprint.layoutId:
            continue
        if plan["activities"] and activity.kind not in plan["activities"]:
            continue
        if (
            not plan["minImages"] <= len(visuals) <= plan["maxImages"]
            or len(activity.content) < plan["minContentItems"]
        ):
            continue
        covered: set[tuple[str, int]] = set()
        elements, reasons = [], []
        for slot_id, binding in plan["slots"].items():
            selected, tokens = [], []
            for ref in binding["sources"]:
                # Catalog/API serialization omits null fields. Restore schema defaults
                # before interpreting a source instead of requiring a literal stop key.
                reference = BindingSource.model_validate(ref)
                items = values[reference.field]
                stop = len(items) if reference.stop is None else min(reference.stop, len(items))
                for i in range(reference.start, stop):
                    if (reference.field, i) in required:
                        selected.append(items[i])
                        tokens.append((reference.field, i))
            if not selected:
                if binding["required"]:
                    reasons.append({"slotId": slot_id, "reason": "required_source_missing"})
                continue
            if covered.intersection(tokens):
                reasons.append({"slotId": slot_id, "reason": "duplicate_content"})
            covered.update(tokens)
            if len(selected) > binding["maxItems"]:
                reasons.append(
                    {
                        "slotId": slot_id,
                        "reason": "item_capacity",
                        "items": len(selected),
                        "allowed": binding["maxItems"],
                    }
                )
            if blueprint:
                if slot_id not in blueprint.regions:
                    reasons.append({"slotId": slot_id, "reason": "unplanned_region"})
                    continue
                binding = blueprint.regions[slot_id].binding.model_dump(mode="json")
            visibility = binding["visibility"]
            if visibility == "auto":
                visibility = (
                    "answer"
                    if any(
                        field == "answer"
                        or field == "imageLabel"
                        and activity.kind in {"observe", "check", "guided-practice"}
                        for field, _ in tokens
                    )
                    else "always"
                )
            if not blueprint and binding["questionWhenAnswers"] and activity.answer:
                visibility = "question"
            identifier = page_id + "_" + slot_id
            if len(identifier) > 70:
                identifier = "e_" + hashlib.sha256(identifier.encode()).hexdigest()[:32]
            element = {
                "id": identifier,
                "slotId": slot_id,
                "role": binding["role"],
                "type": binding["kind"],
                "origin": "generated",
                "lastEditedBy": "agent",
                "visibility": visibility,
                "citationIds": [],
            }
            if binding["kind"] == "text":
                if not fits_region(selected, catalog["layouts"][layout_id][slot_id]):
                    reasons.append(
                        {
                            "slotId": slot_id,
                            "reason": "estimated_capacity",
                            "capacity": region_capacity(catalog["layouts"][layout_id][slot_id]),
                        }
                    )
                element["blocks"] = [
                    {
                        "id": identifier + f"_b{i}",
                        "runs": [
                            {
                                "text": line,
                                "tone": "accent" if visibility == "answer" else "default",
                            }
                        ],
                    }
                    for i, line in enumerate(selected)
                ]
            elif len(selected) != 1:
                reasons.append({"slotId": slot_id, "reason": "object_count"})
                continue
            elif binding["kind"] == "image":
                visual, ref = selected[0]
                element.update(assetId=ref["id"], alt=visual.subject, purpose="instructional")
            elif binding["kind"] == "table":
                element.update(selected[0])
            else:
                element.update(latex=selected[0], description=source.heading)
            elements.append(element)
        if required != covered:
            reasons.append(
                {
                    "reason": "unbound_content",
                    "sources": [f"{field}[{i}]" for field, i in sorted(required - covered)],
                }
            )
        # Overlap is valid only when question and answer replace one another.
        for i, first in enumerate(elements):
            f = catalog["layouts"][layout_id][first["slotId"]]["frame"]
            for second in elements[i + 1 :]:
                g = catalog["layouts"][layout_id][second["slotId"]]["frame"]
                overlap = (
                    min(f["x"] + f["w"], g["x"] + g["w"]) - max(f["x"], g["x"]) > 0.1
                    and min(f["y"] + f["h"], g["y"] + g["h"]) - max(f["y"], g["y"]) > 0.1
                )
                if overlap and {first["visibility"], second["visibility"]} != {
                    "question",
                    "answer",
                }:
                    reasons.append(
                        {
                            "reason": "simultaneous_overlap",
                            "slots": [first["slotId"], second["slotId"]],
                        }
                    )
        if reasons:
            failures.append({"layoutId": layout_id, "issues": reasons})
        else:
            # Actual image ratios participate before rendering. Contain never crops instructional images.
            wasted = 0
            for element in elements:
                if element["type"] == "image":
                    ref = next(ref for _, ref in visuals if ref["id"] == element["assetId"])
                    if ref.get("width") and ref.get("height"):
                        f = catalog["layouts"][layout_id][element["slotId"]]["frame"]
                        ratio = ref["width"] / ref["height"] / (f["w"] / f["h"])
                        wasted += 1 - min(ratio, 1 / ratio)
            candidates.append((plan["priority"] - wasted * 100, layout_id, elements))
    if not candidates:
        raise AppError(
            422,
            "template_binding_failed",
            "没有能完整容纳本页教学内容的兼容版式，请调整该页内容或模板绑定",
            pageId=page_id,
            activity=activity.kind,
            candidates=failures,
        )
    _, layout_id, elements = max(candidates, key=lambda item: (item[0], item[1]))
    return layout_id, elements
