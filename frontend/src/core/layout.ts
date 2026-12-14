import type { Catalog, Element, Page, Slot } from './types'

export function resolveSlot(page: Page, element: Element, catalog: Catalog, themeId = 'jade'): Slot {
  const slots = catalog.themeLayouts?.[themeId]?.[page.layoutId] ?? catalog.layouts[page.layoutId]
  const bound = element.slotId ? slots?.[element.slotId] : undefined
  if (!bound && !element.frameOverride) throw new Error(`版式 ${page.layoutId} 中没有槽位 ${element.slotId}`)
  let slot: Slot = bound ? { ...bound } : { frame: element.frameOverride!, fontSizePt: 24, lineHeight: 1.45 }
  if (page.layoutVariant === 'compact') {
    const compact = catalog.compactStyles?.[element.role]
    if (compact) slot = {
      ...slot,
      ...compact,
      fontSizePt: page.classroom ? Math.max(28, Math.min(slot.fontSizePt, compact.fontSizePt)) : Math.min(slot.fontSizePt, compact.fontSizePt),
      lineHeight: Math.min(slot.lineHeight, compact.lineHeight),
    }
  }
  if (element.frameOverride) slot.frame = element.frameOverride
  if (element.visualOverride?.fontSizePt != null) slot.fontSizePt = element.visualOverride.fontSizePt
  if (element.visualOverride?.align) slot.align = element.visualOverride.align
  return slot
}
