<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import type { WebPage } from '../api/native'
import { slideAnimation } from '../presentation/transitions'
import NativeCanvas from './NativeCanvas.vue'

const props = defineProps<{page: WebPage; aspect: number; step: number; reverse?: boolean;active?:boolean}>()
const emit = defineEmits<{busy: [boolean];mediaBusy:[boolean]}>()
const displayed = shallowRef(props.page), displayedStep = ref(props.step)
const outgoing = shallowRef<{page: WebPage; step: number}>()
const incomingLayer = ref<HTMLElement>(), outgoingLayer = ref<HTMLElement>()
const outgoingOnTop = ref(false)
const switching=ref(false),canvas=ref<InstanceType<typeof NativeCanvas>>()
let serial = 0, animations: Animation[] = [], preloadTimer: ReturnType<typeof setTimeout> | undefined
let motion: MediaQueryList | undefined, releasePreload: (() => void) | undefined

function cancelAnimations() {
  for (const animation of animations) animation.cancel()
  animations = []
}
function stopPreload() {
  clearTimeout(preloadTimer);preloadTimer = undefined
  releasePreload?.();releasePreload = undefined
}
async function prepare(page: WebPage) {
  const urls = [...new Set([page.backgroundUrl, ...page.objects.flatMap(item => [item.kind === 'image'?item.imageUrl:'',item.posterUrl??''])].filter(Boolean))]
  const images = urls.map(url => new Promise<void>(resolve => {
    const image = new Image()
    image.onload = () => resolve();image.onerror = () => resolve();image.src = url
    if (image.complete) resolve()
  }))
  await Promise.race([Promise.all(images), new Promise<void>(resolve => {releasePreload = resolve;preloadTimer = setTimeout(resolve, 1500)})])
}
function finish() {
  cancelAnimations();outgoing.value = undefined;switching.value=false;emit('busy', false)
}
async function display(page: WebPage, step: number) {
  const token = ++serial
  stopPreload();cancelAnimations()
  if (page.id === displayed.value.id) {
    displayed.value = page;displayedStep.value = step;finish();return
  }
  const previous = {page:canvas.value?.snapshotPage()??displayed.value,step:displayedStep.value}
  canvas.value?.stopMedia();switching.value=true;emit('mediaBusy',false)
  emit('busy', true)
  const transition = props.reverse ? previous.page.transition : page.transition
  const plan = slideAnimation(transition, props.reverse)
  await prepare(page)
  if (token !== serial) return
  stopPreload()
  outgoing.value = previous;outgoingOnTop.value = plan?.outgoingOnTop ?? false
  displayed.value = page;displayedStep.value = step
  await nextTick()
  if (token !== serial) return
  if (!plan || motion?.matches || !incomingLayer.value?.animate || !outgoingLayer.value?.animate) {finish();return}
  try {
    const options: KeyframeAnimationOptions = {duration: plan.duration, easing: 'ease-in-out', fill: 'both'}
    if (plan.incoming) animations.push(incomingLayer.value.animate(plan.incoming, options))
    if (plan.outgoing) animations.push(outgoingLayer.value.animate(plan.outgoing, options))
    await Promise.all(animations.map(animation => animation.finished))
  } catch (error) {
    if (token === serial && !(error instanceof DOMException && error.name === 'AbortError')) console.warn('Page transition could not be displayed', error)
  } finally {
    if (token === serial) finish()
  }
}
function motionChanged() {if (motion?.matches && outgoing.value) finish()}
watch(() => [props.page, props.step] as const, ([page, step]) => {void display(page, step)})
onMounted(() => {motion = window.matchMedia('(prefers-reduced-motion: reduce)');motion.addEventListener('change', motionChanged)})
onBeforeUnmount(() => {canvas.value?.stopMedia();serial++;stopPreload();cancelAnimations();motion?.removeEventListener('change', motionChanged);emit('busy', false);emit('mediaBusy',false)})
defineExpose({stopMedia:()=>canvas.value?.stopMedia()})
</script>

<template>
  <div class="slide-transition-stage" :style="{aspectRatio: String(aspect)}">
    <div v-if="outgoing" ref="outgoingLayer" class="slide-transition-layer slide-transition-outgoing" :class="{'on-top': outgoingOnTop}" aria-hidden="true" inert>
      <NativeCanvas :page="outgoing.page" :aspect="aspect" playback :step="outgoing.step" :media-active="false"/>
    </div>
    <div ref="incomingLayer" class="slide-transition-layer slide-transition-incoming">
      <NativeCanvas :key="displayed.id" ref="canvas" :page="displayed" :aspect="aspect" playback :step="displayedStep" :media-active="active!==false && !switching && displayed.id===page.id" @media-busy="emit('mediaBusy',$event)"/>
    </div>
  </div>
</template>

<style scoped>
.slide-transition-stage{position:relative;width:100%;overflow:hidden;background:#000;isolation:isolate}
.slide-transition-layer{position:absolute;inset:0;width:100%;height:100%;transform-origin:center;backface-visibility:hidden}
.slide-transition-outgoing{z-index:1;pointer-events:none}.slide-transition-incoming{z-index:2}.slide-transition-outgoing.on-top{z-index:3}
</style>
