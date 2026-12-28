"""Deterministic native page order, with body-only reuse for custom page counts."""

from app.core.errors import AppError
from app.schemas.generation import MAX_PAGES, MIN_PAGES
from app.schemas.native_planning import NativeSequencePage


def resolve_page_count(requested: int | None, template_pages: int) -> int:
    if not MIN_PAGES <= template_pages <= MAX_PAGES:
        raise AppError(422, "template_page_count", "请选择包含封面、正文和结束页的完整模板")
    if requested is None:
        return template_pages
    minimum, maximum = min(4, template_pages), max(20, template_pages)
    if not minimum <= requested <= maximum:
        raise AppError(422, "page_count", f"当前模板可生成 {minimum}–{maximum} 页课件")
    return requested


def _capabilities(page, media_planning=False):
    pictures = sum(slot.kind == "image" for slot in page.slots)
    mask = (1 if pictures else 8) | (2 if pictures > 1 else 0) | (4 if any(slot.presentation == "answer-reveal" for slot in page.slots) else 0)
    if media_planning:
        mask |= (16 if any(slot.kind == "audio" for slot in page.slots) else 0) | (32 if any(slot.kind == "video" for slot in page.slots) else 0)
    return mask


def _ordered_subset(pages, count, media_planning=False):
    """Preserve source order and represent available capabilities before spacing."""
    states = {(0, 0): (0, ())}
    for index, page in enumerate(pages):
        updated = dict(states)
        for (taken, mask), (distance, selected) in states.items():
            if taken >= count:
                continue
            spacing = abs(index * (count - 1) - taken * (len(pages) - 1)) if count > 1 else abs(2 * index - len(pages) + 1)
            key = (taken + 1, mask | _capabilities(page, media_planning))
            candidate = (distance + spacing, (*selected, index))
            if key not in updated or candidate < updated[key]:
                updated[key] = candidate
        states = updated
    _, _, indices = min((-mask.bit_count(), distance, selected) for (taken, mask), (distance, selected) in states.items() if taken == count)
    return [pages[index] for index in indices]


def ordered_native_sequence(bindings, scanned, page_count, has_images, *, media_planning=False):
    page_count = resolve_page_count(page_count, len(scanned["slides"]))
    by_slide = {page.slideId: page for page in bindings.prototypes}
    pages, omitted = [], []
    # p:sldIdLst order is authoritative; neither object IDs nor names imply order.
    for slide in scanned["slides"]:
        page = by_slide.get(slide["slideId"])
        if page is None:
            continue
        if not media_planning and not has_images and any(slot.kind == "image" and (slot.required or slot.minItems or slot.empty == "reject") for slot in page.slots):
            omitted.append({"templatePageId": page.id, "sourcePageNumber": slide["pageNumber"], "reason": "本轮没有可用教学图片来源，此页必须填图"})
        else:
            pages.append(page)
    covers = [page for page in pages if page.role == "cover"]
    summaries = [page for page in pages if page.role == "ending"]
    bodies = [page for page in pages if page.role == "body"]
    cover = next(iter(covers), None)
    summary = next(iter(reversed(summaries)), None)
    if cover is None or summary is None or not bodies:
        raise AppError(422, "native_template_sequence", "模板无法按当前素材范围组成封面、正文和总结，请核对模板解析结果或素材来源", omittedPages=omitted)
    # All middle prototypes share the same selection and reuse rules.
    count = page_count - 2
    selected = _ordered_subset(bodies, count, media_planning) if count < len(bodies) else [bodies[index % len(bodies)] for index in range(count)]
    prototypes = [cover, *selected, summary]
    source_numbers = {slide["slideId"]: slide["pageNumber"] for slide in scanned["slides"]}
    sequence = [
        NativeSequencePage(
            pageId=f"p{index + 1}", pageIndex=index, templatePageId=page.id,
            sourceSlideId=page.slideId, sourcePageNumber=source_numbers[page.slideId],
            cycle=0 if page.role != "body" else (index - 1) // len(bodies) + 1,
        )
        for index, page in enumerate(prototypes)
    ]
    return sequence, omitted
