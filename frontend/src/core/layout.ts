import type { Catalog, Element, Page, Slot } from './types'

export function resolveSlot(page: Page, element: Element, catalog: Catalog): Slot {
  const slot = catalog.layouts[page.layoutId]?.[element.slotId]
  if (!slot) throw new Error(`版式 ${page.layoutId} 中没有槽位 ${element.slotId}`)
  return slot
}
