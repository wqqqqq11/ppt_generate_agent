"""Resolve template targets to actual editable objects; source XML ids never escape import."""

from app.schemas.document import Doc, Element
from app.schemas.presentation import PageTimeline


def page_timeline(page, catalog, *, reveal=True):
    groups: dict[int, list[dict]] = {}
    hidden = []
    by_slot: dict[str, list[Element]] = {}
    for element in page.elements:
        if element.slotId:
            by_slot.setdefault(element.slotId, []).append(element)
    for binding in catalog["layoutEntrances"][page.layoutId]:
        kind, identifier = binding["target"].split(":")
        targets = (
            [{"kind": "element", "id": e.id} for e in by_slot.get(identifier, [])]
            if kind == "slot"
            else [{"kind": "decoration", "id": identifier}]
        )
        for target in targets:
            if (
                target["kind"] == "element"
                and next(e for e in page.elements if e.id == target["id"]).visibility == "answer"
            ):
                continue
            hidden.append(target)
            groups.setdefault(binding["order"], []).append(
                {
                    "target": target,
                    "operation": "enter",
                    "effect": catalog["entranceEffects"][binding["effect"]],
                }
            )
    steps = [
        {"id": f"entrance_{order}", "animations": animations}
        for order, animations in sorted(groups.items())
    ]
    if reveal and any(e.visibility == "answer" for e in page.elements):
        actions = []
        for e in page.elements:
            if e.visibility == "always":
                continue
            target = {"kind": "element", "id": e.id}
            if e.visibility == "answer":
                hidden.append(target)
            actions.append(
                {
                    "target": target,
                    "operation": "show" if e.visibility == "answer" else "hide",
                    "effect": {"id": "answer-reveal", "durationMs": 0, "delayMs": 0},
                }
            )
        steps.append({"id": "answer-reveal", "animations": actions})
    return PageTimeline.model_validate({"initialHidden": hidden, "steps": steps})


def resolve_timelines(document, catalog):
    data = document.model_dump(mode="json")
    for original, page in zip(document.pages, data["pages"], strict=True):
        page["timeline"] = page_timeline(original, catalog).model_dump(mode="json")
    return Doc.model_validate(data)
