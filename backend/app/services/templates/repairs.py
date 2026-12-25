"""Scope semantic repairs to conflicting objects and preserve all other choices."""

from collections import Counter

from app.core.errors import AppError
from app.schemas.template_recognition import PageRecognitionChoices
from app.services.templates.diagnostics import validation_issues
from app.services.templates.naming import validate_named_slide

REPAIRABLE = {
    "template_recognition_objects", "template_recognition_type", "template_recognition_slot",
    "template_recognition_distribution", "template_reading_order", "template_recognition_label",
    "template_label_visibility", "paragraph_capacity", "required_capacity", "source_distribution",
    "answer_animation", "answer_animation_order", "animation_order_unknown",
    "label_binding", "label_duplicate", "label_unlinked",
}


def repair_scope(slide, choices, failure):
    declarations = validate_named_slide(slide)
    dynamic = {index for index, obj in enumerate(slide["objects"]) if declarations[obj["id"]]["kind"] != "fixed"}
    by_id = {obj["id"]: index for index, obj in enumerate(slide["objects"])}
    by_name = {obj["name"]: index for index, obj in enumerate(slide["objects"])}
    orders = Counter(choice.readingOrder for choice in choices.objects if choice.objectIndex in dynamic)
    ordered = sorted((choice for choice in choices.objects if choice.objectIndex in dynamic), key=lambda choice: (choice.readingOrder, choice.objectIndex))
    targets = set()
    for issue in validation_issues(failure):
        located = set(issue.get("objectIndices") or [])
        object_id = issue.get("objectId") or str(issue.get("slotId", "")).removeprefix("slot_")
        if object_id in by_id:
            located.add(by_id[object_id])
        if issue.get("objectName") in by_name:
            located.add(by_name[issue["objectName"]])
        loc = issue.get("loc") or []
        slot_error = len(loc) > 1 and loc[0] == "slots" and isinstance(loc[1], int) and 0 <= loc[1] < len(ordered)
        if slot_error:
            located.add(ordered[loc[1]].objectIndex)
        if issue["code"] not in REPAIRABLE and not slot_error:
            return None
        if issue["code"] == "template_reading_order":
            located.update(choice.objectIndex for choice in ordered if orders[choice.readingOrder] > 1)
        if issue.get("field"):
            located.update(choice.objectIndex for choice in ordered if issue["field"] in choice.sources)
        if issue["code"] in {"template_recognition_label", "template_label_visibility", "label_binding", "label_duplicate", "label_unlinked"}:
            located.update(choice.objectIndex for choice in ordered if declarations[slide["objects"][choice.objectIndex]["id"]]["kind"] == "image" or "imageLabel" in choice.sources)
        if issue["code"] in {"answer_animation_order", "animation_order_unknown"}:
            located.update(choice.objectIndex for choice in ordered if "answer" in choice.sources or choice.revealLabel)
            located.update(by_id[record["objectId"]] for record in issue.get("blockingObjects", []) if record.get("objectId") in by_id)
        located &= dynamic
        if not located:
            return None
        targets.update(located)
    # Image/label ownership is a joint decision, including duplicate owners.
    while True:
        expanded = targets | {index for choice in ordered if choice.labelObjectIndex is not None and (choice.objectIndex in targets or choice.labelObjectIndex in targets) for index in (choice.objectIndex, choice.labelObjectIndex) if index in dynamic}
        if expanded == targets:
            return sorted(targets) or None
        targets = expanded


def repair_context(context, choices, targets, failure):
    editable = set(targets)
    return {
        **context,
        "objects": [obj for obj in context["objects"] if obj["objectIndex"] in editable],
        "protectedObjects": [obj for obj in context["objects"] if obj["objectIndex"] not in editable],
        "currentChoices": [choice.model_dump(mode="json") for choice in choices.objects],
        "repair": {"editableObjectIndices": targets, "validation": failure},
    }


def apply_repair(slide, previous, repair, targets):
    if repair.unresolvedReason:
        raise AppError(422, "template_recognition_unresolved", f"无法安全修复，请整理源模板：{repair.unresolvedReason}", pageNumber=slide["pageNumber"], reason=repair.unresolvedReason, objectIndices=targets)
    indices = [choice.objectIndex for choice in repair.objects]
    if len(indices) != len(set(indices)) or set(indices) != set(targets):
        raise AppError(422, "template_recognition_repair_scope", "局部修复必须完整且仅修改指定对象", pageNumber=slide["pageNumber"], expected=targets, actual=indices)
    replacements = {choice.objectIndex: choice for choice in repair.objects}
    old = {choice.objectIndex: choice for choice in previous.objects}
    if all(old.get(index) == replacement for index, replacement in replacements.items()):
        raise AppError(422, "template_recognition_repair_no_progress", "局部修复未改变失败对象，已停止重复调用；原识别结果保留", pageNumber=slide["pageNumber"], objectIndices=targets)
    declarations = validate_named_slide(slide)
    dynamic = {index for index, obj in enumerate(slide["objects"]) if declarations[obj["id"]]["kind"] != "fixed"}
    preserved = [choice for choice in previous.objects if choice.objectIndex in dynamic and choice.objectIndex not in replacements]
    return PageRecognitionChoices(**previous.model_dump(exclude={"objects"}), objects=sorted([*preserved, *repair.objects], key=lambda choice: choice.objectIndex))
