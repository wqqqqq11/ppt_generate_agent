<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { CSSProperties } from 'vue'
import type { WebFrame, WebObject, WebPage } from '../api/native'

const props = defineProps<{ page: WebPage; aspect: number; selectedId?: string; disabled?: boolean; playback?: boolean; step?: number }>()
const emit = defineEmits<{select:[string];frame:[string,WebFrame];text:[string,string];editing:[boolean]}>()
const outer = ref<HTMLElement>(), logical = ref<HTMLElement>(), backgroundFailed = ref(false), mediaFailed = ref(false)
let observer:ResizeObserver | undefined
let active:{id:string;node:HTMLElement;before:string} | undefined
let gesture:{id:string;frame:WebFrame;x:number;y:number;pointer:number;resize:boolean;node:HTMLElement} | undefined
const height = computed(() => 1280 / props.aspect)
function finishText(cancel=false) {
  if(!active)return
  const previous=active;active=undefined
  const text=previous.node.innerText.replace(/\r/g,'').replace(/\n$/,'')
  previous.node.contentEditable='false';emit('editing',false)
  if(cancel)previous.node.innerText=previous.before
  else if(text!==previous.before)emit('text',previous.id,text)
}
function item(event:Event) {
  const node=event.target instanceof Element?event.target.closest<HTMLElement>('[data-native-object]'):null
  const object=props.page.objects.find(o=>o.id===node?.dataset.nativeObject)
  return node && object?{node,object}:undefined
}
function edit(event:Event) {
  const found=item(event)
  if(props.disabled || props.playback || !found?.object.canEditText)return
  finishText();emit('select',found.object.id)
  const node=found.node.querySelector<HTMLElement>('.web-native-text')
  if(!node)return
  active={id:found.object.id,node,before:found.object.text ?? ''}
  node.innerText=active.before;node.contentEditable='plaintext-only';node.focus();emit('editing',true)
}
function down(event:PointerEvent) {
  if(props.disabled || props.playback || event.button!==0 || active)return
  const found=item(event)
  if(!found){emit('select','');return}
  emit('select',found.object.id)
  if(!found.object.canTransform)return
  gesture={id:found.object.id,frame:{...found.object.frame},x:event.clientX,y:event.clientY,pointer:event.pointerId,resize:(event.target as HTMLElement).classList.contains('web-native-resize'),node:found.node}
  found.node.setPointerCapture(event.pointerId)
}
function move(event:PointerEvent) {
  if(!gesture || event.pointerId!==gesture.pointer || !outer.value)return
  const rectangle=outer.value.getBoundingClientRect()
  const dx=(event.clientX-gesture.x)/rectangle.width*100,dy=(event.clientY-gesture.y)/rectangle.height*100
  const frame={...gesture.frame}
  if(gesture.resize){frame.w=Math.max(1,Math.min(100-frame.x,frame.w+dx));frame.h=Math.max(1,Math.min(100-frame.y,frame.h+dy))}
  else{frame.x=Math.max(0,Math.min(100-frame.w,frame.x+dx));frame.y=Math.max(0,Math.min(100-frame.h,frame.y+dy))}
  Object.assign(gesture.node.style,{left:`${frame.x}%`,top:`${frame.y}%`,width:`${frame.w}%`,height:`${frame.h}%`})
  event.preventDefault()
}
function up(event:PointerEvent) {
  if(!gesture || event.pointerId!==gesture.pointer)return
  const previous=gesture;gesture=undefined
  if(previous.node.hasPointerCapture(event.pointerId))previous.node.releasePointerCapture(event.pointerId)
  const frame={x:parseFloat(previous.node.style.left),y:parseFloat(previous.node.style.top),w:parseFloat(previous.node.style.width),h:parseFloat(previous.node.style.height)}
  Object.assign(previous.node.style,{left:`${previous.frame.x}%`,top:`${previous.frame.y}%`,width:`${previous.frame.w}%`,height:`${previous.frame.h}%`})
  if(JSON.stringify(frame)!==JSON.stringify(previous.frame))emit('frame',previous.id,frame)
}
function cancel() { if(gesture){const previous=gesture;gesture=undefined;Object.assign(previous.node.style,{left:`${previous.frame.x}%`,top:`${previous.frame.y}%`,width:`${previous.frame.w}%`,height:`${previous.frame.h}%`})} }
function key(event:KeyboardEvent) {
  if(active){if(event.key==='Escape'){event.preventDefault();finishText(true)}return}
  if(props.disabled || props.playback)return
  const found=item(event);if(!found)return
  if(event.key==='Enter'){event.preventDefault();edit(event);return}
  if(['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key)){
    if(!found.object.canTransform)return
    event.preventDefault();const frame={...found.object.frame},delta=event.shiftKey?1:.2
    frame.x=Math.max(0,Math.min(100-frame.w,frame.x+(event.key==='ArrowLeft'?-delta:event.key==='ArrowRight'?delta:0)))
    frame.y=Math.max(0,Math.min(100-frame.h,frame.y+(event.key==='ArrowUp'?-delta:event.key==='ArrowDown'?delta:0)))
    emit('frame',found.object.id,frame)
  }
}
function box(object:WebObject) {const f=object.frame;return {left:`${f.x}%`,top:`${f.y}%`,width:`${f.w}%`,height:`${f.h}%`}}
function visible(object:WebObject){return !props.playback || object.entranceStep==null || object.entranceStep<=(props.step??0)}
function textStyle(object:WebObject){return object.style as CSSProperties}
function cropView(object:WebObject){const crop=object.crop,width=object.imageWidth??1,height=object.imageHeight??1;return `${(crop?.x??0)*width} ${(crop?.y??0)*height} ${(crop?.w??1)*width} ${(crop?.h??1)*height}`}
function resize(){if(outer.value && logical.value){const scale=outer.value.clientWidth/1280;logical.value.style.transform=`scale(${scale})`;if(scale>0)outer.value.style.setProperty('--native-handle-size',`${(outer.value.clientWidth<600?44:24)/scale}px`)}}
watch(()=>props.page.id,()=>{finishText();backgroundFailed.value=false;mediaFailed.value=false})
watch(()=>[props.aspect,props.page],()=>void nextTick(resize))
onMounted(()=>{observer=new ResizeObserver(resize);if(outer.value)observer.observe(outer.value);resize()})
onBeforeUnmount(()=>{observer?.disconnect();active=undefined;gesture=undefined})
defineExpose({finishText})
</script>
<template>
  <div ref="outer" class="native-web-canvas" :style="{aspectRatio:String(aspect)}">
    <div ref="logical" class="native-web-logical" :style="{height:`${height}px`}" @pointerdown="down" @pointermove="move" @pointerup="up" @pointercancel="cancel" @dblclick="edit" @keydown="key" @focusin="event=>{const found=item(event);if(found && !playback)emit('select',found.object.id)}">
      <img class="native-web-background" :src="page.backgroundUrl" alt="原生页面背景" draggable="false" @error="backgroundFailed=true">
      <div v-for="object in page.objects" :key="object.id" :data-native-object="object.id" class="web-native-object" :class="{'is-selected':!playback && selectedId===object.id,'is-hidden':!visible(object),'is-playing':playback}" :style="box(object)" :tabindex="playback?-1:0" :aria-hidden="playback && !visible(object)" :aria-label="object.name" role="group">
        <div v-if="object.kind==='text'" class="web-native-text" :style="textStyle(object)" @blur="finishText()" v-text="object.text"/>
        <svg v-else class="web-native-image" :viewBox="cropView(object)" preserveAspectRatio="xMidYMid meet" role="img" :aria-label="object.name"><image :href="object.imageUrl" x="0" y="0" :width="object.imageWidth" :height="object.imageHeight" @error="mediaFailed=true"/></svg>
        <span v-if="!playback && !disabled && object.canTransform && selectedId===object.id" class="web-native-resize" aria-hidden="true"/>
      </div>
    </div>
    <p v-if="backgroundFailed || mediaFailed" class="native-canvas-error" role="alert">部分画布资源未能加载，请重新载入后继续。</p>
  </div>
</template>
<style scoped>
.native-web-canvas{position:relative;width:100%;min-width:0;background:white;overflow:hidden}.native-web-logical{position:absolute;left:0;top:0;width:1280px;transform-origin:top left}.native-web-background{position:absolute;inset:0;width:100%;height:100%;pointer-events:none;user-select:none}.web-native-object{position:absolute;touch-action:none;cursor:move;outline:none}.web-native-object.is-selected{outline:2px solid #166b5c;outline-offset:2px}.web-native-object:focus-visible{outline:3px solid #245eae}.web-native-text{display:flex;flex-direction:column;box-sizing:border-box;width:100%;height:100%;white-space:pre-wrap;overflow-wrap:anywhere;user-select:none}.web-native-text[contenteditable=plaintext-only]{user-select:text;cursor:text;outline:2px solid #166b5c;background:#ffffffed}.web-native-image{display:block;width:100%;height:100%;pointer-events:none;overflow:hidden}.web-native-resize{position:absolute;right:-12px;bottom:-12px;width:24px;height:24px;border:3px solid white;border-radius:4px;background:#166b5c;cursor:nwse-resize}.is-playing{cursor:default;transition:opacity .3s ease,transform .3s ease}.is-playing.is-hidden{opacity:0;transform:translateY(8px);pointer-events:none}.native-canvas-error{position:absolute;left:12px;bottom:12px;background:#fff1dc;color:#923e25;padding:10px;font-size:12px}@media(prefers-reduced-motion:reduce){.is-playing{transition:none}}
.web-native-resize{right:calc(var(--native-handle-size,24px) / -2);bottom:calc(var(--native-handle-size,24px) / -2);width:var(--native-handle-size,24px);height:var(--native-handle-size,24px)}
</style>
