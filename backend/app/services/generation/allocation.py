"""Derive contiguous teaching sources within each native region's total budget."""

from app.core.errors import AppError
from app.schemas.native_template import NativeSource

ALLOCATION_POLICY = "shared-region-budget/1"


def source_limits(slot, prototype=None):
    limits = []
    for source in slot.sources:
        count = min(slot.maxItems, (source.stop or source.start + slot.maxItems) - source.start)
        if source.field in {"heading", "task", "support"}:
            count = min(1, count)
        later = prototype is not None and source.stop is not None and any(
            other.id != slot.id and any(item.field == source.field and item.start >= source.stop for item in other.sources)
            for other in prototype.slots
        )
        limits.append({"field": source.field, "maxItems": count, "reservedItems": source.stop - source.start if later else None})
    return limits


def execution_prototypes(bindings):
    """Keep immutable bindings intact; derive reproducible per-job source slices."""
    result = {}
    for original in bindings.prototypes:
        if not original.enabled:
            continue
        page = original.model_copy(deep=True)
        shared_overflow = any(
            slot.kind == "text" and len(slot.sources) > 1
            and any(source.field in {"content", "answer"} for source in slot.sources)
            and sum(1 if source.field in {"heading", "task", "support"} else (source.stop or source.start + slot.maxItems) - source.start for source in slot.sources) > slot.maxItems
            for slot in page.slots
        )
        if not shared_overflow:
            result[page.id] = page
            continue
        cursors = {"content": 0, "answer": 0}
        for slot in page.slots:
            if slot.kind != "text":
                continue
            reserved = sum(
                1 if source.field in {"heading", "task", "support"}
                else min(slot.maxItems, (source.stop or source.start + slot.maxItems) - source.start)
                for source in slot.sources if source.field not in cursors
            )
            remaining = max(0, slot.maxItems - reserved)
            assigned = []
            for source in slot.sources:
                if source.field not in cursors:
                    assigned.append(source)
                    continue
                count = min(remaining, (source.stop or source.start + slot.maxItems) - source.start)
                if count:
                    start = cursors[source.field]
                    assigned.append(NativeSource(field=source.field, start=start, stop=start + count if source.stop is not None else None))
                    cursors[source.field] += count
                    remaining -= count
            if not assigned:
                raise AppError(422, "native_region_contract", "原生区域没有可分配的教学来源", pageNumber=page.pageNumber, slotId=slot.id, objectName=slot.name)
            slot.sources = assigned
        result[page.id] = page
    return result
