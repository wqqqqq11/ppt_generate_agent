import type { Catalog, Element, Page, Slot } from './types'

export function resolveSlot(page: Page, element: Element, catalog: Catalog): Slot {
  const slot = catalog.layouts[page.layoutId]?.[element.slotId]
  if (!slot) throw new Error(`版式 ${page.layoutId} 中没有槽位 ${element.slotId}`)
  if (page.layoutVariant === 'compact') {
    const compact = catalog.compactStyles?.[element.role]
    if (compact) return {
      ...slot,
      ...compact,
      fontSizePt: Math.min(slot.fontSizePt, compact.fontSizePt),
      lineHeight: Math.min(slot.lineHeight, compact.lineHeight),
    }
  }
  return slot
}
