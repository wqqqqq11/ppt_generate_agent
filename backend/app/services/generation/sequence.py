"""Deterministic native page order, with body-only reuse for custom page counts."""

from app.core.errors import AppError
from app.schemas.native_planning import NativeSequencePage
from app.services.templates.constants import BODY_ACTIVITIES


def _capabilities(page):
    pictures = sum(slot.kind == "image" for slot in page.slots)
    return (1 if pictures else 8) | (2 if pictures > 1 else 0) | (4 if any(slot.presentation == "answer-reveal" for slot in page.slots) else 0)


def _ordered_subset(pages, count):
    """Preserve source order and represent available capabilities before spacing."""
    states = {(0, 0): (0, ())}
    for index, page in enumerate(pages):
        updated = dict(states)
        for (taken, mask), (distance, selected) in states.items():
            if taken >= count:
                continue
            spacing = abs(index * (count - 1) - taken * (len(pages) - 1)) if count > 1 else abs(2 * index - len(pages) + 1)
            key = (taken + 1, mask | _capabilities(page))
            candidate = (distance + spacing, (*selected, index))
            if key not in updated or candidate < updated[key]:
                updated[key] = candidate
        states = updated
    _, _, indices = min((-mask.bit_count(), distance, selected) for (taken, mask), (distance, selected) in states.items() if taken == count)
    return [pages[index] for index in indices]


def ordered_native_sequence(bindings, scanned, page_count, has_images):
    if not 4 <= page_count <= 20:
        raise AppError(422, "page_count", "课件页数须为 4–20 页")
    enabled = {page.slideId: page for page in bindings.prototypes if page.enabled}
    pages, omitted = [], []
    # p:sldIdLst order is authoritative; neither object IDs nor names imply order.
    for slide in scanned["slides"]:
        page = enabled.get(slide["slideId"])
        if page is None:
            continue
        if not has_images and any(slot.kind == "image" and (slot.required or slot.minItems or slot.empty == "reject") for slot in page.slots):
            omitted.append({"templatePageId": page.id, "sourcePageNumber": slide["pageNumber"], "reason": "本轮没有可用教学图片来源，此页必须填图"})
        else:
            pages.append(page)
    covers = [page for page in pages if page.activities == ["cover"]]
    summaries = [page for page in pages if page.activities == ["summary"]]
    bodies = [page for page in pages if any(activity in BODY_ACTIVITIES for activity in page.activities)]
    cover = next(iter(covers), next((page for page in pages if "cover" in page.activities), None))
    summary = next(iter(reversed(summaries)), next((page for page in reversed(pages) if "summary" in page.activities), None))
    if cover is None or summary is None or not bodies:
        raise AppError(422, "native_template_sequence", "模板无法按当前素材范围组成封面、正文和总结，请核对模板解析结果或素材来源", omittedPages=omitted)
    count = page_count - 2
    selected = _ordered_subset(bodies, count) if count < len(bodies) else [bodies[index % len(bodies)] for index in range(count)]
    prototypes = [cover, *selected, summary]
    source_numbers = {slide["slideId"]: slide["pageNumber"] for slide in scanned["slides"]}
    sequence = [
        NativeSequencePage(
            pageId=f"p{index + 1}", pageIndex=index, templatePageId=page.id,
            sourceSlideId=page.slideId, sourcePageNumber=source_numbers[page.slideId],
            cycle=0 if index in {0, page_count - 1} else (index - 1) // len(bodies) + 1,
        )
        for index, page in enumerate(prototypes)
    ]
    return sequence, omitted
