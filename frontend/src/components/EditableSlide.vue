<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { renderSlide, measureSlide, waitForSlide } from '../core/rendering'
import { resolveSlot } from '../core/layout'
import type { Catalog, Doc, Page, Diagnostic, Frame, Element } from '../core/types'

const props = defineProps<{ doc: Doc; page: Page; catalog: Catalog; disabled?: boolean; selectedId?: string; revealed?: boolean }>()
const emit = defineEmits<{ measured: [Diagnostic[]]; failed: [string]; select: [string]; frame: [string, Frame]; text: [string, string]; editing: [boolean] }>()
const outer = ref<HTMLElement>(), inner = ref<HTMLElement>()
let observer: ResizeObserver | undefined, generation = 0
let activeText: { element: Element; content: HTMLElement; original: string } | undefined
let gesture: { id: string; start: Frame; x: number; y: number; resize: boolean; frame: Frame; box: HTMLElement; pointerId: number } | undefined
const scale = () => (outer.value?.clientWidth ?? 1280) / 1280
function selected() {
  inner.value?.querySelectorAll<HTMLElement>('.cw-element').forEach(box => { box.dataset.selected = String(box.dataset.elementId === props.selectedId) })
}
function find(target: EventTarget | null) {
  const box = target instanceof HTMLElement ? target.closest<HTMLElement>('.cw-element') : null
  const element = props.page.elements.find(item => item.id === box?.dataset.elementId)
  return box && element ? { box, element } : undefined
}
function finishText(cancel = false) {
  if (!activeText) return
  const { element, content, original } = activeText
  activeText = undefined
  const value = content.innerText.replace(/\r/g, '').replace(/\n$/, '')
  content.contentEditable = 'false'; content.removeAttribute('role'); content.classList.remove('cw-editing')
  emit('editing', false)
  if (!cancel && value !== original) emit('text', element.id, value)
  else if (cancel) draw()
}
function edit(element: Element, box: HTMLElement) {
  if (props.disabled || element.locked || element.type !== 'text') return
  finishText()
  const content = box.querySelector<HTMLElement>('.cw-content')!
  const original = element.blocks.map(b => b.runs.map(r => r.text).join('')).join('\n')
  // Normalize paragraph DOM only while editing; no pasted HTML is accepted.
  content.textContent = original
  content.style.whiteSpace = 'pre-wrap'
  content.contentEditable = 'plaintext-only'; content.setAttribute('role', 'textbox'); content.setAttribute('aria-label', '直接编辑文字')
  content.classList.add('cw-editing'); activeText = { element, content, original }
  content.addEventListener('blur', () => finishText(), { once: true })
  content.focus(); emit('editing', true)
  const range = document.createRange(); range.selectNodeContents(content); range.collapse(false)
  const selection = window.getSelection(); selection?.removeAllRanges(); selection?.addRange(range)
}
function down(event: PointerEvent) {
  if (event.button !== 0 || props.disabled || activeText) return
  const item = find(event.target)
  if (!item) return
  const wasSelected = props.selectedId === item.element.id
  emit('select', item.element.id)
  if (event.pointerType === 'touch' && !wasSelected) return
  if (item.element.locked) return
  const start = { ...resolveSlot(props.page, item.element, props.catalog, props.doc.spec.themeRef.id).frame }
  gesture = { id: item.element.id, start, frame: start, x: event.clientX, y: event.clientY, resize: (event.target as HTMLElement).classList.contains('cw-resize'), box: item.box, pointerId: event.pointerId }
  item.box.setPointerCapture(event.pointerId)
}
function move(event: PointerEvent) {
  if (!gesture || event.pointerId !== gesture.pointerId) return
  const dx = (event.clientX - gesture.x) / scale(), dy = (event.clientY - gesture.y) / scale()
  if (Math.abs(dx) + Math.abs(dy) < 2) return
  event.preventDefault()
  const { start, resize, box } = gesture
  const frame = resize
    ? { ...start, w: Math.max(48, Math.min(1280 - start.x, start.w + dx)), h: Math.max(32, Math.min(720 - start.y, start.h + dy)) }
    : { ...start, x: Math.max(0, Math.min(1280 - start.w, start.x + dx)), y: Math.max(0, Math.min(720 - start.h, start.y + dy)) }
  gesture.frame = frame
  Object.assign(box.style, { left: `${frame.x}px`, top: `${frame.y}px`, width: `${frame.w}px`, height: `${frame.h}px` })
}
function up(event: PointerEvent) {
  if (!gesture || event.pointerId !== gesture.pointerId) return
  const completed = gesture; gesture = undefined
  if (completed.box.hasPointerCapture(event.pointerId)) completed.box.releasePointerCapture(event.pointerId)
  if (JSON.stringify(completed.start) !== JSON.stringify(completed.frame)) emit('frame', completed.id, completed.frame)
}
function cancel() { if (gesture) { gesture = undefined; draw() } }
function key(event: KeyboardEvent) {
  if (activeText) { if (event.key === 'Escape') { event.preventDefault(); finishText(true) }; return }
  const item = find(event.target)
  if (!item || props.disabled || item.element.locked) return
  if (event.key === 'Enter' && item.element.type === 'text') { event.preventDefault(); edit(item.element, item.box); return }
  if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) {
    event.preventDefault(); const frame = { ...resolveSlot(props.page, item.element, props.catalog, props.doc.spec.themeRef.id).frame }
    const delta = event.shiftKey ? 10 : 1
    frame.x = Math.max(0, Math.min(1280-frame.w, frame.x + (event.key === 'ArrowLeft' ? -delta : event.key === 'ArrowRight' ? delta : 0)))
    frame.y = Math.max(0, Math.min(720-frame.h, frame.y + (event.key === 'ArrowUp' ? -delta : event.key === 'ArrowDown' ? delta : 0)))
    emit('frame', item.element.id, frame)
  }
}
async function draw() {
  const current = ++generation; await nextTick()
  if (!inner.value || activeText) return
  try {
    const focused = inner.value.contains(document.activeElement) ? props.selectedId : undefined
    const slide = renderSlide(inner.value, props.page, props.doc, props.catalog, {}, props.revealed)
    for (const element of props.page.elements) {
      const box = slide.querySelector<HTMLElement>(`[data-element-id="${CSS.escape(element.id)}"]`)!
      box.tabIndex = 0; box.setAttribute('role', 'group'); box.setAttribute('aria-label', `${element.type === 'text' ? '文字' : element.type === 'image' ? '图片' : '对象'}：${element.type === 'image' ? element.alt : element.role}${element.locked ? '，已锁定' : ''}`)
      box.dataset.locked = String(element.locked)
      if (!element.locked) { const handle = document.createElement('span'); handle.className = 'cw-resize'; handle.setAttribute('aria-hidden', 'true'); box.append(handle) }
    }
    selected()
    if (focused) slide.querySelector<HTMLElement>(`[data-element-id="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true })
    await waitForSlide(slide)
    if (current !== generation) return
    const transform = inner.value.style.transform
    inner.value.style.transform = 'none'
    try { emit('measured', measureSlide(slide, props.page, props.doc, props.catalog).diagnostics) }
    finally { inner.value.style.transform = transform }
  } catch (error) { if (current === generation) emit('failed', error instanceof DOMException && error.name === 'EncodingError' ? '图片未能加载，请检查素材或重新载入课件' : error instanceof Error ? error.message : '画布加载失败') }
}
function resize() {
  if (inner.value) inner.value.style.transform = `scale(${scale()})`
  const handleSize = (outer.value?.clientWidth ?? 1280) < 600 ? 44 : 24
  outer.value?.style.setProperty('--edit-handle-size', `${handleSize / scale()}px`)
}
onMounted(() => { observer = new ResizeObserver(resize); if (outer.value) observer.observe(outer.value); draw(); resize() })
onBeforeUnmount(() => { observer?.disconnect(); generation++; activeText = undefined; gesture = undefined })
watch(() => [props.page, props.doc.spec.themeRef.id, props.revealed], draw, { deep: true })
watch(() => props.selectedId, selected)
defineExpose({ finishText })
</script>
<template>
  <div ref="outer" class="slide-viewport editable-viewport">
    <div ref="inner" class="slide-logical" @pointerdown="down" @pointermove="move" @pointerup="up" @pointercancel="cancel" @keydown="key" @dblclick="event => { const item = find(event.target); if (item) edit(item.element, item.box) }" @focusin="event => { const item = find(event.target); if (item) emit('select', item.element.id) }" />
  </div>
</template>
