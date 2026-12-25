"""Log actionable native-template failures without dumping model inputs."""

import json
import logging

logger = logging.getLogger("ppt_agent.native_templates")
LOCATION_FIELDS = ("pageNumber", "slideId", "prototypeId", "slotId", "objectId", "objectName", "outputPageNumber", "paragraphIndex", "runIndex", "availableRuns", "expected", "actual", "loc", "field", "part", "uncompressedBytes", "compressedBytes", "actualBytes", "actualEntries", "limitEntries", "objectIndices", "invalidObjectIndices", "requiredItems", "maxItems", "sources", "answerSteps", "blockingObjects", "validationErrors")


def validation_issues(node, inherited=None, depth=0):
    context = dict(inherited or {})
    context.update({key: node[key] for key in LOCATION_FIELDS if node.get(key) is not None})
    context["code"] = node.get("code") or node.get("type") or context.get("code", "template_invalid")
    context["reason"] = node.get("message") or node.get("msg") or context.get("reason", "模板校验失败")
    children = [node[key] for key in ("details", "validation", "failure") if isinstance(node.get(key), dict) and node[key]]
    children.extend(item for item in (node.get("issues") or []) if isinstance(item, dict))
    if children and depth < 8:
        for child in children:
            yield from validation_issues(child, context, depth + 1)
    else:
        yield context


def log_template_failure(template_id, stage, attempt, failure, scanned=None, page_number=None, level=logging.WARNING):
    """Report each nested reason with source-page and real-object identity."""
    slides = (scanned or {}).get("slides") or []
    count = 0
    for issue in validation_issues(failure, {"pageNumber": page_number} if page_number is not None else {}):
        count += 1
        if count > 200:
            continue
        page = next((page for page in slides if page["pageNumber"] == issue.get("pageNumber") or page["slideId"] == issue.get("slideId") or f"prototype_{page['slideId']}" == issue.get("prototypeId")), None)
        object_id = issue.get("objectId")
        if not object_id and str(issue.get("slotId", "")).startswith("slot_"):
            object_id = issue["slotId"][5:]
        obj = next((obj for obj in page["objects"] if obj["id"] == object_id or object_id is None and obj["name"] == issue.get("objectName")), None) if page else None
        details = {key: issue[key] for key in LOCATION_FIELDS if key in issue and key not in {"pageNumber", "slideId", "objectId", "objectName", "slotId", "prototypeId"}}
        logger.log(level, "template_validation_issue template_id=%s import_attempt=%s stage=%s page_number=%s slide_id=%s object_id=%s object_name=%r slot_id=%s code=%s reason=%r details=%s",
                   template_id, attempt if attempt is not None else "-", stage,
                   page["pageNumber"] if page else issue.get("pageNumber", "-"),
                   page["slideId"] if page else issue.get("slideId", "-"),
                   obj["id"] if obj else object_id or "-", obj["name"] if obj else issue.get("objectName", "-"),
                   issue.get("slotId", "-"), issue["code"], str(issue["reason"])[:2000],
                   json.dumps(details, ensure_ascii=False, default=str))
    if count > 200:
        logger.log(level, "template_validation_issues_truncated template_id=%s stage=%s total=%s logged=200", template_id, stage, count)
