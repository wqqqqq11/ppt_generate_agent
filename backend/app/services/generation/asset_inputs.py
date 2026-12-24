"""Bind retrieved images and native media, checkpointing layout revalidation."""

import copy
import hashlib

from app.core.errors import AppError
from app.core.identifiers import fingerprint
from app.core.storage import LocalStorage
from app.repositories.models import Asset
from app.schemas.assets import AssetRef, PreparedVisual
from app.schemas.native_planning import NativeOutlinePreflight
from app.services.generation.assembly import render_native_page
from app.services.generation.planning import load_native_preflight
from app.services.generation.regions import blueprint_text_formatting, build_native_blueprint
from app.services.materials.generation import material_rows
from app.services.materials.native_media import prepare_native_media
from app.services.pptx.layout import LAYOUT_POLICY


def finalize_asset_inputs(job, native_input, settings, sessions, *, deadline, ensure_active, checkpoint):
    pptx, bindings, scanned = native_input
    with sessions() as db:
        outline, preflight = load_native_preflight(job, bindings, scanned, settings, db, require_assets=False)
        rows = material_rows(db, job.id)
        tasks = {(link.page_id, link.slot_id): task for link, task in rows}
        for page in preflight.pages:
            for requirement in page.pendingMedia:
                task = tasks.get((page.pageId, requirement.slotId))
                if task is None or task.status != "succeeded" or not task.asset_id:
                    raise AppError(409, "native_materials_pending", "素材尚未完整取回，不能填写课件", pageId=page.pageId, slotId=requirement.slotId)
    state = copy.deepcopy(job.native_planning)
    state.setdefault("confirmedInput", state["validatedInput"])
    state.setdefault("materializedPages", {})
    state.setdefault("materializedLayout", {})
    pages, validations = [], []
    for index, (planned, previous) in enumerate(zip(outline.pages, preflight.pages, strict=True)):
        ensure_active()
        if not previous.pendingMedia:
            pages.append(previous)
            validations.append(preflight.layoutValidation[index])
            continue
        prepared = {item.sourceIndex if item.sourceIndex is not None else position: item for position, item in enumerate(previous.materials)}
        media_assets = {item.slotId: item for item in previous.mediaAssets}
        with sessions() as db:
            for requirement in previous.pendingMedia:
                task = tasks[(previous.pageId, requirement.slotId)]
                asset = db.get(Asset, task.asset_id)
                if asset is None:
                    raise AppError(409, "native_asset_missing", "生成素材登记缺失，原任务记录仍保留")
                if requirement.kind != "image":
                    slot = next(slot for slot in previous.prototype.slots if slot.id == requirement.slotId)
                    media_assets[requirement.slotId] = prepare_native_media(requirement, slot, asset, db, settings)
                    continue
                metadata = task.result or {}
                visual = planned.teaching.materials[requirement.sourceIndex].model_copy(deep=True)
                prepared[requirement.sourceIndex] = PreparedVisual(visual=visual, asset=AssetRef(id=asset.id, sha256=asset.sha256, mediaType=asset.media_type, source="素材生成服务", license="AI 生成素材，使用者需核对教学内容及使用权", allowedUses=["display", "export"]), width=metadata.get("width"), height=metadata.get("height"), sourceIndex=requirement.sourceIndex)
            blueprint = build_native_blueprint(planned, previous.prototype, bindings, scanned, [prepared[key] for key in sorted(prepared)], index, blueprint_text_formatting(previous), media_planning=True, media_assets=[media_assets[key] for key in sorted(media_assets)])
            blueprint_hash = fingerprint(blueprint.model_dump(mode="json"))
            validation = state["materializedLayout"].get(blueprint.pageId)
            if not validation or validation.get("blueprintHash") != blueprint_hash:
                rendered = render_native_page(pptx, bindings, scanned, blueprint, db, settings, deadline=deadline)
                validation = {"pageId": blueprint.pageId, "blueprintHash": blueprint_hash, "layoutPolicy": LAYOUT_POLICY, "render": rendered}
            db.commit()
        ensure_active()
        state["materializedPages"][blueprint.pageId] = blueprint.model_dump(mode="json")
        state["materializedLayout"][blueprint.pageId] = validation
        checkpoint(state, "material-finalization")
        pages.append(blueprint)
        validations.append(validation)
    materialized = NativeOutlinePreflight(schemaVersion=preflight.schemaVersion, templateFingerprint=preflight.templateFingerprint, outlineHash=preflight.outlineHash, sequence=preflight.sequence, pages=pages, layoutValidation=validations, imageRetrieval=preflight.imageRetrieval)
    payload = materialized.model_dump_json().encode()
    sha = hashlib.sha256(payload).hexdigest()
    key = f"data/generations/{job.id}/outline-inputs/{sha}.json"
    LocalStorage(settings.data_root).publish(key, payload)
    state["validatedInput"] = {"key": key, "sha256": sha, "outlineHash": materialized.outlineHash}
    state["pendingMedia"] = []
    state["pages"] = {page.pageId: page.model_dump(mode="json") for page in pages}
    state["layoutValidation"] = {item.pageId: item.model_dump(mode="json") for item in materialized.layoutValidation}
    checkpoint(state, "drafting")
    return state
