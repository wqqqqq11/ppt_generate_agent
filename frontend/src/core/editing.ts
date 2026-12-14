import type { Doc, Operation, Element, Block } from './types'

export function textBlocks(element: Element, text: string): Block[] {
  if (element.type !== 'text') return []
  return text.split('\n').map((line, index) => {
    const previous = element.blocks[index]
    return { id: previous?.id ?? crypto.randomUUID().replaceAll('-', ''), type: previous?.type ?? 'paragraph', runs: previous?.runs.map(r => r.text).join('') === line ? previous.runs : [{ text: line, tone: 'default', bold: false, italic: false, underline: false }] }
  })
}

export function applyEditorOperations(source: Doc, operations: Operation[]): Doc {
  const doc: Doc = JSON.parse(JSON.stringify(source))
  for (const op of operations) {
    const element = 'elementId' in op ? doc.pages.flatMap(p => p.elements).find(e => e.id === op.elementId) : undefined
    if (op.op === 'setFrameOverride' && element) element.frameOverride = op.frame
    if (op.op === 'setVisualOverride' && element) element.visualOverride = op.visual
    if (op.op === 'setImageCrop' && element?.type === 'image') element.crop = op.crop
    if (op.op === 'setElementProtection' && element) element.locked = op.locked
    if (op.op === 'replaceImage' && element?.type === 'image') { element.assetId = op.assetId; element.crop = null }
    if (op.op === 'insertElement') doc.pages.find(p => p.id === op.pageId)?.elements.push(JSON.parse(JSON.stringify(op.element)))
    if (op.op === 'deleteElement') for (const page of doc.pages) page.elements = page.elements.filter(e => e.id !== op.elementId)
    if (op.op === 'reorderElements') {
      const page = doc.pages.find(p => p.id === op.pageId)
      if (page) page.elements = op.elementIds.map(id => page.elements.find(e => e.id === id)!)
    }
  }
  return doc
}
