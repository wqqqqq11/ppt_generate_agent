import type { AnimationPreset, Catalog, Element, Page, Slot } from './types'

export function resolveSlot(page: Page, element: Element, catalog: Catalog): Slot {
  const slots = catalog.layouts[page.layoutId]
  if (!slots) throw new Error('页面使用的版式不在当前模板包内')
  const bound = element.slotId ? slots[element.slotId] : undefined
  if (element.slotId && !bound || !bound && !element.frameOverride) throw new Error('页面版式中没有槽位或独立位置')
  let slot: Slot = bound ? { ...bound } : { ...catalog.freeElementStyle, frame: element.frameOverride! }
  if (page.layoutVariant === 'compact') {
    const compact = catalog.compactStyles[element.role]
    if (compact) slot = {
      ...slot, ...compact,
      fontSizePt: page.classroom ? Math.max(catalog.classroomMinimumFontSizePt, Math.min(slot.fontSizePt, compact.fontSizePt)) : Math.min(slot.fontSizePt, compact.fontSizePt),
      lineHeight: Math.min(slot.lineHeight, compact.lineHeight),
    }
  }
  if (element.frameOverride) slot.frame = element.frameOverride
  if (element.visualOverride?.fontSizePt != null) slot.fontSizePt = element.visualOverride.fontSizePt
  if (element.visualOverride?.align) slot.align = element.visualOverride.align
  return slot
}

export function animationPreset(page: Page, catalog: Catalog): AnimationPreset {
  const id = catalog.layoutAnimations[page.layoutId]
  const preset = id ? catalog.animations.presets[id] : undefined
  if (!preset) throw new Error('页面版式引用的动画预设不存在')
  return preset
}
