import katex from 'katex'
import 'katex/dist/katex.min.css'
import '@fontsource/noto-sans-sc/400.css'
import '@fontsource/noto-sans-sc/600.css'
import './slides.css'
import type { Catalog, Doc, Element, Page, PageSnapshot, Run, Theme, Visual } from './types'
import { animationPreset, resolveSlot } from './layout'

const px = (n: number) => `${n}px`
const node = <K extends keyof HTMLElementTagNameMap>(tag: K, className = '') => {
  const value = document.createElement(tag)
  value.className = className
  return value
}
function runColor(run: Run, theme: Theme) {
  if (run.tone === 'accent' || run.tone === 'success') return theme.accent
  if (run.tone === 'muted') return theme.muted
  if (run.tone === 'warning') return theme.warning
  return theme.text
}
function applyRun(span: HTMLElement, run: Run, theme: Theme, tones?: Record<string, {color?: string; backgroundColor?: string}>) {
  span.textContent = run.text
  span.style.fontWeight = run.bold ? '600' : '400'
  span.style.fontStyle = run.italic ? 'italic' : 'normal'
  span.style.textDecoration = run.underline ? 'underline' : 'none'
  span.style.color = runColor(run, theme)
  if (run.tone === 'highlight') span.style.background = theme.highlight
  const tone = tones?.[run.tone ?? 'default']
  if (tone?.color) span.style.color = tone.color
  if (tone?.backgroundColor) span.style.backgroundColor = tone.backgroundColor
}
function applyVisual(box: HTMLElement, spec: Visual, text = true) {
  if (spec.color) box.style.color = spec.color
  if (spec.bold != null) box.style.fontWeight = spec.bold ? '600' : '400'
  if (spec.italic != null) box.style.fontStyle = spec.italic ? 'italic' : 'normal'
  if (spec.underline != null) box.style.textDecoration = spec.underline ? 'underline' : 'none'
  if (spec.fontFamily) box.style.fontFamily = `"${spec.fontFamily}", sans-serif`
  if (text) {
    box.style.display = 'flex'; box.style.flexDirection = 'column'
    box.style.justifyContent = spec.valign === 'middle' ? 'center' : spec.valign === 'bottom' ? 'flex-end' : 'flex-start'
  }
  if (spec.padding) box.style.padding = `${spec.padding.top}px ${spec.padding.right}px ${spec.padding.bottom}px ${spec.padding.left}px`
}
export function renderSlide(host: HTMLElement, page: Page, doc: Doc, catalog: Catalog, assets: Record<string, string> = {}, revealed = false): HTMLElement {
  const theme = catalog.palette
  if (doc.spec.templateId !== catalog.id) throw new Error('课件与模板包不一致')
  const slide = node('article', `cw-slide cw-${page.layoutId}`)
  slide.dataset.pageId = page.id
  slide.setAttribute('aria-label', page.title)
  slide.style.background = theme.background
  slide.style.color = theme.text
  slide.style.fontFamily = `"${catalog.fontFamily}", sans-serif`
  slide.style.setProperty('--table-border', theme.tableBorder)
  slide.style.setProperty('--table-stripe', theme.tableStripe)
  slide.style.setProperty('--table-header-text', theme.tableHeaderText)
  slide.style.setProperty('--formula-background', theme.surface)
  const preset = animationPreset(page, catalog)
  const visible = revealed ? preset.revealedVisibility : preset.initialVisibility
  for (const spec of catalog.decorations[page.layoutId] ?? []) {
    const decoration = node('div', 'cw-decoration')
    decoration.dataset.decorationId = spec.id
    Object.assign(decoration.style, {
      position: 'absolute', left: px(spec.frame.x), top: px(spec.frame.y),
      width: px(spec.frame.w), height: px(spec.frame.h), pointerEvents: 'none',
    })
    if (spec.kind === 'shape') {
      decoration.style.background = spec.fill ?? 'transparent'
      if (spec.stroke && spec.strokeWidthPx) decoration.style.border = `${spec.strokeWidthPx}px ${spec.strokeDash === 'dash' ? 'dashed' : spec.strokeDash === 'dot' ? 'dotted' : 'solid'} ${spec.stroke}`
      decoration.style.borderRadius = spec.preset === 'ellipse' ? '50%' : spec.preset === 'roundRect' ? px(spec.radiusPx) : '0'
    } else if (spec.kind === 'image') {
      const asset = catalog.assets[spec.assetId]
      if (!asset) throw new Error('模板装饰引用的素材不存在')
      const img = node('img')
      img.src = assets['template:' + spec.assetId] ?? asset.url
      img.alt = asset.alt
      img.style.cssText = 'width:100%;height:100%;display:block;'
      img.style.objectFit = spec.fit
      decoration.append(img)
    } else {
      const paragraph = node('p', 'cw-paragraph')
      const span = node('span')
      span.textContent = spec.content === 'subject-grade' ? doc.spec.subject + '  /  ' + doc.spec.grade
        : spec.content === 'page-number' ? String(doc.pages.findIndex(p => p.id === page.id) + 1).padStart(2, '0') : spec.text
      paragraph.append(span)
      decoration.append(paragraph)
      decoration.style.fontSize = spec.fontSizePt + 'pt'
      decoration.style.lineHeight = String(spec.lineHeight)
      decoration.style.color = spec.color
      decoration.style.textAlign = spec.align
      decoration.style.whiteSpace = 'pre-wrap'
      if (spec.bold) span.style.fontWeight = '600'
      if (spec.italic) span.style.fontStyle = 'italic'
      if (spec.underline) span.style.textDecoration = 'underline'
    }
    applyVisual(decoration, spec, spec.kind === 'text')
    slide.append(decoration)
  }
  for (const element of page.elements) {
    const slot = resolveSlot(page, element, catalog)
    const box = node('div', `cw-element cw-${element.type} cw-role-${element.role}`)
    box.dataset.elementId = element.id
    box.hidden = !visible.includes(element.visibility ?? 'always')
    box.style.cssText = `left:${px(slot.frame.x)};top:${px(slot.frame.y)};width:${px(slot.frame.w)};height:${px(slot.frame.h)};font-size:${slot.fontSizePt}pt;line-height:${slot.lineHeight};`
    box.style.textAlign = slot.align ?? 'left'
    applyVisual(box, slot, element.type === 'text')
    const content = node('div', 'cw-content')
    if (element.type === 'text') {
      for (const [blockIndex, block] of element.blocks.entries()) {
        const p = node('p', 'cw-paragraph')
        p.style.marginBottom = px(blockIndex === element.blocks.length - 1 ? 0 : (slot.paragraphAfterPx ?? 16))
        p.dataset.blockId = block.id
        for (const run of block.runs) {
          const span = node('span')
          applyRun(span, run, theme, catalog.tones)
          if (run.tone === 'default' || !run.tone) span.style.color = slot.color ?? (element.role === 'caption' ? theme.muted : theme.text)
          if (run.bold || slot.bold || slot.bold == null && element.role === 'title') span.style.fontWeight = '600'
          if (run.italic || slot.italic) span.style.fontStyle = 'italic'
          if (run.underline || slot.underline) span.style.textDecoration = 'underline'
          p.append(span)
        }
        content.append(p)
      }
    } else if (element.type === 'image') {
      const img = node('img')
      img.src = assets[element.assetId] || `/api/assets/${encodeURIComponent(element.assetId)}`
      img.alt = element.alt
      img.draggable = false
      if (element.crop) {
        const c = element.crop
        content.style.cssText = 'height:100%;overflow:hidden;position:relative;'
        const clip = node('div')
        clip.style.cssText = 'position:absolute;overflow:hidden;'
        img.addEventListener('load', () => {
          const factor = Math.min(slot.frame.w / (img.naturalWidth*c.w), slot.frame.h / (img.naturalHeight*c.h))
          const w = img.naturalWidth*c.w*factor, h = img.naturalHeight*c.h*factor
          Object.assign(clip.style, { width:px(w), height:px(h), left:px((slot.frame.w-w)/2), top:px((slot.frame.h-h)/2) })
          img.style.cssText = `position:absolute;max-width:none;width:${px(img.naturalWidth*factor)};height:${px(img.naturalHeight*factor)};left:${px(-c.x*img.naturalWidth*factor)};top:${px(-c.y*img.naturalHeight*factor)};`
        }, {once:true})
        clip.append(img); content.append(clip)
      }
      else content.append(img)
    } else if (element.type === 'formula') {
      content.classList.add('cw-formula-content')
      content.setAttribute('aria-label', element.description)
      // KaTeX's trust=false rejects links, HTML extensions and external resources.
      try { katex.render(element.latex, content, { displayMode: true, throwOnError: true, trust: false, strict: 'error', maxExpand: 200, maxSize: 20 }) }
      catch { content.textContent = '公式无法排版，请检查 LaTeX'; box.dataset.invalid = 'formula_invalid' }
    } else if (element.type === 'table') {
      const table = node('table')
      table.style.background = theme.background
      const header = node('thead'), headerRow = node('tr')
      for (const label of element.columns) { const th = node('th'); th.textContent = label; th.style.background = theme.accent; th.style.color = theme.tableHeaderText; headerRow.append(th) }
      header.append(headerRow); table.append(header)
      const tbody = node('tbody')
      for (const row of element.rows) {
        const tr = node('tr')
        for (const text of row) { const td = node('td'); td.textContent = text; tr.append(td) }
        tbody.append(tr)
      }
      table.append(tbody); content.append(table)
      for (const cell of table.querySelectorAll<HTMLElement>('th,td')) {
        if (slot.cellPaddingPx !== undefined) cell.style.padding = px(slot.cellPaddingPx)
        cell.style.textAlign = slot.align ?? 'left'
      }
      for (const tr of table.rows) tr.style.height = px((slot.frame.h - (slot.padding?.top ?? 0) - (slot.padding?.bottom ?? 0)) / (element.rows.length + 1))
    } else {
      content.textContent = element.label
      content.style.background = element.preset === 'rect' ? theme.surface : 'transparent'
      content.style.borderBottom = element.preset === 'rect' ? 'none' : `4px solid ${theme.accent}`
    }
    box.append(content); slide.append(box)
  }
  host.replaceChildren(slide)
  return slide
}

export async function waitForSlide(slide: HTMLElement) {
  const text = slide.textContent || '教学课件'
  await Promise.all([
    document.fonts.load('400 24px "Noto Sans SC"', text),
    document.fonts.load('600 24px "Noto Sans SC"', text),
  ])
  await document.fonts.ready
  if (!document.fonts.check('400 24px "Noto Sans SC"', text) || !document.fonts.check('600 24px "Noto Sans SC"', text)) throw new Error('课件字体未加载')
  await Promise.all(Array.from(slide.querySelectorAll('img')).map(async img => { await img.decode() }))
  await new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))
}

// Measure actual browser glyph positions, preserving rich runs across line breaks.
function measuredLines(p: HTMLElement, runs: Run[], title: boolean): Run[][] {
  const lines: Run[][] = []
  let lastY = -Infinity
  Array.from(p.children).forEach((span, index) => {
    const textNode = span.firstChild
    if (!textNode) return
    const computed = getComputedStyle(span)
    const run = { ...runs[index], bold: Number(computed.fontWeight) >= 600 || title, italic: computed.fontStyle === 'italic', underline: computed.textDecorationLine.includes('underline') }
    let offset = 0
    for (const char of Array.from(textNode.textContent || '')) {
      const range = document.createRange()
      range.setStart(textNode, offset); offset += char.length; range.setEnd(textNode, offset)
      const rect = range.getBoundingClientRect()
      if (!lines.length || Math.abs(rect.top - lastY) > 2) { lines.push([]); lastY = rect.top }
      const current = lines[lines.length - 1]!
      const previous = current[current.length - 1]
      if (previous && previous.bold === run.bold && previous.italic === run.italic && previous.underline === run.underline && previous.tone === run.tone) previous.text += char
      else current.push({ ...run, text: char })
    }
  })
  return lines.length ? lines : [[{ text: '', tone: 'default', bold: title, italic: false, underline: false }]]
}

export function measureSlide(slide: HTMLElement, page: Page, doc: Doc, catalog: Catalog): PageSnapshot {
  const theme = catalog.palette
  if (doc.spec.templateId !== catalog.id) throw new Error('课件与模板包不一致')
  const diagnostics: PageSnapshot['diagnostics'] = []
  const elements = page.elements.map(element => {
    const slot = resolveSlot(page, element, catalog)
    const box = slide.querySelector<HTMLElement>(`[data-element-id="${CSS.escape(element.id)}"]`)!
    const wasHidden = box.hidden
    if (wasHidden) { box.hidden = false; box.style.visibility = 'hidden' }
    const content = box.querySelector<HTMLElement>('.cw-content')!
    const contentWidth = content.scrollWidth, contentHeight = content.scrollHeight
    const padding = slot.padding ?? {left:0,top:0,right:0,bottom:0}
    const availableWidth = slot.frame.w - padding.left - padding.right, availableHeight = slot.frame.h - padding.top - padding.bottom
    const issue = (code: string, message: string, measuredWidthPx = contentWidth, measuredHeightPx = contentHeight, allowedWidthPx = availableWidth, allowedHeightPx = availableHeight) => diagnostics.push({ code, message, elementId: element.id, pageId: page.id, severity: 'error', measuredWidthPx, measuredHeightPx, allowedWidthPx, allowedHeightPx })
    if (contentHeight > availableHeight + 2 || contentWidth > availableWidth + 2) issue('text_overflow', '内容超出页面槽位，请缩短内容或调整版式')
    if (slot.frame.x + slot.frame.w > 1280 || slot.frame.y + slot.frame.h > 720) issue('page_overflow', '元素超出页面')
    if (box.dataset.invalid) issue(box.dataset.invalid, '公式无法排版')
    if (element.type === 'table') for (const cell of box.querySelectorAll('td,th')) {
      if (cell.scrollWidth > cell.clientWidth + 2 || cell.scrollHeight > cell.clientHeight + 2) issue('table_overflow', '表格单元格超出可用空间', cell.scrollWidth, cell.scrollHeight, cell.clientWidth, cell.clientHeight)
    }
    const blocks = element.type === 'text' ? Array.from(content.children).map((p, index) => ({ lines: measuredLines(p as HTMLElement, element.blocks[index]!.runs, false), paragraphAfterPx: index === element.blocks.length - 1 ? 0 : (slot.paragraphAfterPx ?? 16) })) : []
    const result = { id: element.id, frame: slot.frame, fontSizePt: slot.fontSizePt, lineHeightPx: slot.fontSizePt * 4 / 3 * slot.lineHeight, align: slot.align ?? 'left', color: slot.color ?? (element.role === 'caption' ? theme.muted : theme.text), fontFamily: slot.fontFamily ?? catalog.fontFamily, bold: slot.bold, italic: slot.italic, underline: slot.underline, valign: slot.valign ?? 'top', padding, contentWidth, contentHeight, blocks, ...(slot.cellPaddingPx === undefined ? {} : { cellPaddingPx: slot.cellPaddingPx }) }
    if (wasHidden) { box.hidden = true; box.style.visibility = '' }
    return result
  })
  const decorations: PageSnapshot['decorations'] = []
  for (const decoration of slide.querySelectorAll<HTMLElement>('[data-decoration-id]')) {
    const paragraph = decoration.querySelector<HTMLElement>('p')
    if (paragraph) decorations.push({id: decoration.dataset.decorationId!, lines: measuredLines(paragraph, [{text: paragraph.textContent ?? '', bold: false, italic: false, underline: false, tone: 'default'}], false).map(line => line.map(run => run.text).join(''))})
    if (decoration.scrollWidth > decoration.clientWidth + 2 || decoration.scrollHeight > decoration.clientHeight + 2) {
      diagnostics.push({ code: 'decoration_overflow', pageId: page.id, elementId: 'template_' + decoration.dataset.decorationId, message: '模板装饰文字超出区域', severity: 'error' })
    }
  }
  return { pageId: page.id, elements, decorations, diagnostics }
}
