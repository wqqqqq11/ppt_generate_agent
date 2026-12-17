<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { measureSlide, renderSlide, waitForSlide } from '../core/rendering'
import { timelineFor, showTimeline } from '../core/timeline'
import type { Catalog, Doc, Page, Diagnostic } from '../core/types'
const props = defineProps<{ doc: Doc; page: Page; catalog: Catalog; thumbnail?: boolean; revealed?: boolean; step?: number }>()
const emit = defineEmits<{ measured: [Diagnostic[]]; failed: [string] }>()
const outer = ref<HTMLElement>(), inner = ref<HTMLElement>()
let observer: ResizeObserver | undefined
let generation = 0
let lastPage = '', lastStep = 0
async function draw() {
  const current = ++generation
  await nextTick()
  if (!inner.value) return
  try {
    const slide = renderSlide(inner.value, props.page, props.doc, props.catalog, {}, props.revealed)
    if (props.step !== undefined) slide.style.visibility = 'hidden'
    await waitForSlide(slide)
    if (current !== generation || props.thumbnail) return
    // Measurements are taken at logical 1280×720; visible scaling is excluded.
    const transform = inner.value.style.transform
    inner.value.style.transform = 'none'
    const result = measureSlide(slide, props.page, props.doc, props.catalog)
    inner.value.style.transform = transform
    emit('measured', result.diagnostics)
    if (props.step !== undefined) {
      showTimeline(slide, timelineFor(props.page, props.catalog), props.step, lastPage === props.page.id && props.step === lastStep + 1)
      lastPage=props.page.id; lastStep=props.step
      slide.style.visibility = ''
    }
  } catch (error) { if (current === generation) emit('failed', error instanceof DOMException && error.name === 'EncodingError' ? '图片未能加载，请返回编辑检查素材' : error instanceof Error ? error.message : '课件资源加载失败') }
}
function resize() { if (outer.value && inner.value) inner.value.style.transform = `scale(${outer.value.clientWidth / 1280})` }
onMounted(() => { observer = new ResizeObserver(resize); if (outer.value) observer.observe(outer.value); draw(); resize() })
onBeforeUnmount(() => { observer?.disconnect(); generation++ })
watch(() => [props.page, props.doc.spec.templateId, props.revealed, props.step, props.catalog.fingerprint], draw, { deep: true })
</script>
<template><div ref="outer" class="slide-viewport" :aria-hidden="thumbnail || undefined"><div ref="inner" class="slide-logical" /></div></template>
