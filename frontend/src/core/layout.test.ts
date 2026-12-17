import { describe, expect, it } from 'vitest'
import { resolveSlot } from './layout'
import type { Catalog, Element, Page } from './types'
import raw from '../../../definitions/templates/clean-light/layouts.json'
import styles from '../../../definitions/templates/clean-light/styles.json'

describe('template package layout contract', () => {
  const catalog = {
    layouts: {text: {
      title: {...raw.layouts.text.slots.title, fontSizePt:34, lineHeight:1.2},
      main: {...raw.layouts.text.slots.main, fontSizePt:30, lineHeight:1.25},
    }},
    compactStyles: {body:{fontSizePt:24,lineHeight:1.2,paragraphAfterPx:4}},
    freeElementStyle: {fontSizePt:30,lineHeight:1.25},
    classroomMinimumFontSizePt: styles.classroomMinimumFontSizePt,
  } as unknown as Catalog
  it('has valid page geometry and no overlaps for all registered non-decorative slots', () => {
    for (const slots of Object.values(catalog.layouts)) {
      const frames = Object.values(slots).map(s => s.frame)
      for (const frame of frames) {
        expect(frame.x).toBeGreaterThanOrEqual(0)
        expect(frame.y).toBeGreaterThanOrEqual(0)
        expect(frame.x + frame.w).toBeLessThanOrEqual(1280)
        expect(frame.y + frame.h).toBeLessThanOrEqual(720)
      }
      for (let i=0;i<frames.length;i++) for(let j=i+1;j<frames.length;j++) {
        const a=frames[i]!, b=frames[j]!
        expect(a.x+a.w<=b.x || b.x+b.w<=a.x || a.y+a.h<=b.y || b.y+b.h<=a.y).toBe(true)
      }
    }
  })
  it('rejects a missing slot rather than using guessed geometry', () => {
    expect(() => resolveSlot({ layoutId:'text' } as Page, {slotId:'not-registered'} as Element, catalog)).toThrow('没有槽位')
  })
  it('applies bounded compact styles without changing slot geometry or default pages', () => {
    const page = { layoutId: 'text', layoutVariant: 'compact' } as Page
    const element = { slotId: 'main', role: 'body' } as Element
    const compact = resolveSlot(page, element, catalog)
    expect(compact.fontSizePt).toBe(24)
    expect(compact.paragraphAfterPx).toBe(4)
    expect(compact.frame).toEqual(catalog.layouts.text!.main!.frame)
    expect(resolveSlot({ layoutId: 'text' } as Page, element, catalog).fontSizePt).toBe(30)
  })
  it('keeps manual geometry and readable typography when a page is compacted', () => {
    const element = { slotId: 'main', role: 'body', frameOverride: {x:100,y:240,w:500,h:200}, visualOverride: {fontSizePt:24,align:'center'} } as Element
    const resolved = resolveSlot({layoutId:'text',layoutVariant:'compact'} as Page, element, catalog)
    expect(resolved.frame).toEqual(element.frameOverride)
    expect(resolved.fontSizePt).toBe(24)
    expect(resolved.align).toBe('center')
    expect(catalog.layouts.text!.main!.fontSizePt).toBe(30)
  })
  it('supports an independent text object without an invented template slot', () => {
    const element = {slotId:null,role:'body',frameOverride:{x:100,y:240,w:500,h:200}} as Element
    expect(resolveSlot({layoutId:'text'} as Page, element, catalog).frame).toEqual(element.frameOverride)
  })
})
