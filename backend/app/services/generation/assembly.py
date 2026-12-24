"""Render confirmed teaching pages and publish native courseware with source evidence."""

from types import SimpleNamespace

from app.core.errors import AppError
from app.core.identifiers import digest, new_id
from app.core.storage import LocalStorage
from app.schemas.generation import ClassroomDraftPage, LearningActivity
from app.schemas.native_template import NativeDeck, ObjectDisposition
from app.services.generation.filling import fill_native
from app.services.pptx.render import render_native


def render_native_page(pptx, bindings, scanned, blueprint, db, settings, *, deadline):
    """Validate a real filled page before exposing its teaching arrangement."""
    pending = bool(getattr(blueprint, "pendingMedia", []))
    preview_labels = [[item.label for item in blueprint.teaching.materials]] if pending else None
    if pending:
        # This unpublished derivative measures new text against native geometry.
        # Source examples stay native; they are never reported as generated media.
        blueprint = blueprint.model_copy(deep=True)
        prototype = blueprint.prototype
        retained = [slot for slot in prototype.slots if slot.kind != "text"]
        prototype.objects.extend(ObjectDisposition(target=slot.target, action="keep", name=slot.name, semanticHint=slot.semanticHint, example=slot.example, animations=slot.animations, media=slot.media) for slot in retained)
        prototype.slots = [slot for slot in prototype.slots if slot.kind == "text"]
        blueprint.materials = []
        blueprint.teaching = blueprint.teaching.model_copy(update={"materials": [], "media": []})
        blueprint.pendingMedia = []
    teaching = blueprint.teaching
    page = ClassroomDraftPage(heading=blueprint.title, activity=LearningActivity(kind=blueprint.activityType, prompt=teaching.firstDisplay.prompt, content=teaching.firstDisplay.content, responseFrame=teaching.firstDisplay.support, answer=teaching.answerPlan, materials=teaching.materials))
    try:
        payload, _, expected, layout = fill_native(pptx, bindings, scanned, SimpleNamespace(pages=[page]), [blueprint], db, settings, **({"preview_image_labels": preview_labels} if pending else {}))
        result = render_native(payload, settings, 1, expected, layout_pages=layout, publish=False, deadline=deadline)
        if pending:
            result.update(scope="text-and-template-geometry", mediaValidated=False)
        return result
    except AppError as error:
        error.details.update(pageIndex=blueprint.pageIndex, pageId=blueprint.pageId)
        raise


def native_document(job, request, outline, draft, materials, blueprints, template_input, db, settings):
    pptx, bindings, scanned = template_input
    blocks = {block["id"]: (material, block) for material in materials for block in material.parsed["blocks"]}
    evidence = []
    for index, (planned, page) in enumerate(zip(outline.pages, draft.pages, strict=True)):
        for citation in page.citations:
            entry = blocks.get(citation.blockId)
            if entry is None or citation.quote not in entry[1]["text"]:
                raise AppError(422, "citation_invalid", "资料引用未通过原文核对", pageIndex=index)
            evidence.append({"pageId": blueprints[index].pageId, "sourceId": entry[0].id, "blockId": citation.blockId, "quote": citation.quote, "contentHash": digest(entry[1]["text"].encode()), "location": entry[1]["location"], "status": "needs-review"})
        if request.sourceMode == "strict" and planned.kind not in {"cover", "scene", "practice", "assessment", "summary"} and not page.citations:
            raise AppError(422, "citation_missing", "严格模式下的知识讲解页缺少资料引用", pageIndex=index)
    payload, preservation, expected, layout = fill_native(pptx, bindings, scanned, draft, blueprints, db, settings)
    render = render_native(payload, settings, len(draft.pages), expected, layout_pages=layout)
    doc_id, sha = new_id(), digest(payload)
    key = f"data/native-decks/{doc_id}/objects/{sha}/deck.pptx"
    LocalStorage(settings.data_root).publish(key, payload)
    metadata = {"outline": outline.model_dump(mode="json"), "content": draft.model_dump(mode="json"), "evidence": evidence, "sources": [{"id": m.id, "sha256": m.sha256} for m in materials], "templateInput": job.template_input, "preservation": preservation, "templateSequence": job.native_planning["sequence"], "knowledgePoints": [{"pageId": page["pageId"], "points": page["knowledgePoints"]} for page in job.native_planning["selection"]["pages"]]}
    document = NativeDeck(docId=doc_id, revision=1, title=outline.title, subject=outline.subject, grade=outline.grade, templateId=bindings.templateId, templateName=bindings.name, pptxSha256=sha, pageCount=len(draft.pages), render=render, metadata=metadata)
    if job.native_planning.get("materialTasks"):
        document.metadata["assetGeneration"] = job.native_planning["materialTasks"]
    return document, key
