<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { CSSProperties } from 'vue'
import type { WebFrame, WebObject, WebPage } from '../api/native'
import { useNativeMedia } from '../composables/useNativeMedia'

const props = defineProps<{ page: WebPage; aspect: number; selectedId?: string; disabled?: boolean; playback?: boolean; step?: number; mediaActive?:boolean }>()
const emit = defineEmits<{select:[string];frame:[string,WebFrame];text:[string,string];editing:[boolean];mediaBusy:[boolean]}>()
const media=useNativeMedia(()=>props.page,()=>props.step??0,()=>props.mediaActive!==false,()=>!!props.playback)
const audioObjects=computed(()=>props.page.objects.filter(object=>object.kind==='audio'))
const videoObjects=computed(()=>props.page.objects.filter(object=>object.kind==='video'))
const audioPanel=ref(''),videoPanel=ref('')
const availableMedia=computed(()=>props.page.objects.filter(object=>(object.kind==='audio'||object.kind==='video') && visible(object)))
const canvasObjects=computed(()=>props.page.objects.filter(object=>object.inlineMedia!==false))
watch(media.blocking,value=>emit('mediaBusy',value),{immediate:true})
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
  if(props.playback){const found=item(event);if(found && ['Enter',' '].includes(event.key) && media.trigger(found.object.id)){event.preventDefault();event.stopPropagation()}return}
  if(props.disabled)return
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
function hasTrigger(id:string){return props.page.objects.some(object=>object.playback?.cues.some(cue=>cue.triggerObjectId===id))}
function objectClick(event:MouseEvent,object:WebObject){if(props.playback && media.trigger(object.id)){event.stopPropagation();event.preventDefault()}}
function audioClick(object:WebObject){audioPanel.value=object.id;if(!props.playback || !media.trigger(object.id))media.toggle(object.id)}
function audioControls(object:WebObject){return props.mediaActive!==false && visible(object) && (audioPanel.value===object.id || media.states[object.id]?.playing || media.states[object.id]?.waiting || !!media.states[object.id]?.error)}
function videoControls(object:WebObject){return props.mediaActive!==false && visible(object) && (videoPanel.value===object.id || media.states[object.id]?.playing || media.states[object.id]?.waiting || !!media.states[object.id]?.error)}
function mediaEnd(object:WebObject){return Math.max(0,Math.min(object.playback?.endSeconds??Infinity,(media.states[object.id]?.duration??0)-(object.playback?.endTrimSeconds??0)))}
function timeLabel(value=0){return `${Math.floor(value/60)}:${String(Math.floor(value%60)).padStart(2,'0')}`}
function openMediaControls(object:WebObject){if(object.kind==='audio')audioPanel.value=object.id;else videoPanel.value=object.id}
function visible(object:WebObject){return !props.playback || object.entranceStep==null || object.entranceStep<=(props.step??0)}
function textStyle(object:WebObject){return object.style as CSSProperties}
function cropView(object:WebObject){const crop=object.crop,width=object.imageWidth??1,height=object.imageHeight??1;return `${(crop?.x??0)*width} ${(crop?.y??0)*height} ${(crop?.w??1)*width} ${(crop?.h??1)*height}`}
function resize(){if(outer.value && logical.value){const scale=outer.value.clientWidth/1280;logical.value.style.transform=`scale(${scale})`;if(scale>0)outer.value.style.setProperty('--native-handle-size',`${(outer.value.clientWidth<600?44:24)/scale}px`)}}
watch(()=>props.page.id,()=>{finishText();backgroundFailed.value=false;mediaFailed.value=false;audioPanel.value='';videoPanel.value=''})
watch(()=>[props.aspect,props.page],()=>void nextTick(resize))
onMounted(()=>{observer=new ResizeObserver(resize);if(outer.value)observer.observe(outer.value);resize()})
onBeforeUnmount(()=>{observer?.disconnect();active=undefined;gesture=undefined;emit('mediaBusy',false)})
function snapshotPage():WebPage{const posters=media.snapshot();return {...props.page,objects:props.page.objects.map(object=>({...object,posterUrl:posters[object.id]??object.posterUrl,mediaUrl:object.kind==='audio'||object.kind==='video'?'':object.mediaUrl}))}}
defineExpose({finishText,stopMedia:()=>media.stopAll(),snapshotPage})
</script>
<template>
  <div ref="outer" class="native-web-canvas" :style="{aspectRatio:String(aspect)}">
    <div ref="logical" class="native-web-logical" :style="{height:`${height}px`}" @pointerdown="down" @pointermove="move" @pointerup="up" @pointercancel="cancel" @dblclick="edit" @keydown="key" @focusin="event=>{const found=item(event);if(found && !playback)emit('select',found.object.id)}">
      <img class="native-web-background" :src="page.backgroundUrl" alt="原生页面背景" draggable="false" @error="backgroundFailed=true">
      <div v-for="object in canvasObjects" :key="object.id" :data-native-object="object.id" class="web-native-object" :class="{'is-selected':!playback && selectedId===object.id,'is-hidden':!visible(object),'is-playing':playback}" :style="box(object)" :tabindex="playback && !hasTrigger(object.id)?-1:0" :inert="playback && !visible(object)" :aria-hidden="playback && !visible(object)" :aria-label="object.name" :role="playback && hasTrigger(object.id)?'button':'group'" @click="objectClick($event,object)">
        <div v-if="object.kind==='text'" class="web-native-text" :style="textStyle(object)" @blur="finishText()" v-text="object.text"/>
        <svg v-else-if="object.kind==='image'" class="web-native-image" :viewBox="cropView(object)" preserveAspectRatio="xMidYMid meet" role="img" :aria-label="object.name"><image :href="object.imageUrl" x="0" y="0" :width="object.imageWidth" :height="object.imageHeight" @error="mediaFailed=true"/></svg>
        <template v-else-if="object.kind==='video'">
          <video :ref="media.bind(object.id)" class="web-native-video" :src="object.mediaUrl||undefined" :poster="object.posterUrl||undefined" controls playsinline preload="metadata" :aria-label="object.name" @click.stop @pointerdown.stop="videoPanel=object.id" @keydown.stop />
          <div v-if="media.states[object.id]?.error" class="native-media-error" role="alert" @click.stop @pointerdown.stop @keydown.stop><p>{{ media.states[object.id]?.error }}</p><button type="button" @click="media.play(object.id)">点击播放</button><button v-if="playback" type="button" @click="media.skip(object.id)">跳过此媒体</button></div>
          <button v-else-if="playback && !media.states[object.id]?.done && !media.states[object.id]?.skipped" type="button" class="native-media-skip" @click.stop="media.skip(object.id)" @pointerdown.stop @keydown.stop>跳过此媒体</button>
        </template>
        <button v-else-if="object.kind==='audio'" type="button" class="web-native-audio-button" :aria-label="`${media.states[object.id]?.playing?'暂停':'播放'}：${object.name}`" :aria-pressed="!!media.states[object.id]?.playing" @click.stop="audioClick(object)" @pointerdown.stop @keydown.stop><img v-if="object.posterUrl" :src="object.posterUrl" alt="" draggable="false"><span aria-hidden="true">{{ media.states[object.id]?.playing?'Ⅱ':'▶' }}</span></button>
        <span v-if="!playback && !disabled && object.canTransform && selectedId===object.id" class="web-native-resize" aria-hidden="true"/>
      </div>
    </div>
    <details v-if="availableMedia.length && mediaActive!==false" class="native-media-picker" @click.stop @pointerdown.stop @keydown.stop><summary>音视频 · {{ availableMedia.length }}</summary><button v-for="object in availableMedia" :key="object.id" type="button" @click="openMediaControls(object)">{{ object.name }} · 显示控件</button></details>
    <section v-if="audioObjects.length || videoObjects.length" class="native-audio-tray" aria-label="本页音视频控制" @click.stop @pointerdown.stop @keydown.stop>
      <div v-for="object in videoObjects" v-show="videoControls(object)" :key="object.id" class="native-audio-controls">
        <div>
          <strong>{{ object.name }}</strong>
          <button type="button" class="text-button" @click="media.toggle(object.id)">{{ media.states[object.id]?.playing?'暂停':'播放' }}</button>
          <button type="button" class="text-button" @click="media.play(object.id,object.playback?.startSeconds??0)">从头播放</button>
          <button v-if="playback" type="button" class="text-button" @click="media.skip(object.id);videoPanel=''">跳过</button>
          <button type="button" class="text-button" @click="media.skip(object.id);videoPanel=''">停止并收起</button>
        </div>
        <video v-if="object.inlineMedia===false" :ref="media.bind(object.id)" class="native-external-video" :src="object.mediaUrl||undefined" :poster="object.posterUrl||undefined" controls playsinline preload="metadata" :aria-label="object.name" />
        <div class="native-video-seek">
          <span>{{ timeLabel(media.states[object.id]?.position) }}</span>
          <input type="range" :min="object.playback?.startSeconds??0" :max="mediaEnd(object)" step="0.1" :value="media.states[object.id]?.position??0" :disabled="mediaEnd(object)<=(object.playback?.startSeconds??0)" :aria-label="`${object.name}播放位置`" @input="media.seekTo(object.id,Number(($event.target as HTMLInputElement).value))">
          <span>{{ timeLabel(mediaEnd(object)) }}</span>
        </div>
        <p v-if="media.states[object.id]?.error" role="alert">{{ media.states[object.id]?.error }}</p>
      </div>
      <div v-for="object in audioObjects" v-show="audioControls(object)" :key="object.id" class="native-audio-controls"><div><strong>{{ object.name }}</strong><button type="button" class="text-button" @click="audioPanel='';media.toggle(object.id)" :disabled="!media.states[object.id]?.playing">暂停</button><button v-if="playback" type="button" class="text-button" @click="media.skip(object.id);audioPanel=''">跳过</button><button type="button" class="text-button" @click="media.skip(object.id);audioPanel=''">停止并收起</button></div><audio :ref="media.bind(object.id)" :src="object.mediaUrl||undefined" controls preload="metadata" :aria-label="object.name"/><p v-if="media.states[object.id]?.error" role="alert">{{ media.states[object.id]?.error }}</p><button v-if="media.states[object.id]?.error" type="button" class="text-button" @click="media.play(object.id)">点击播放</button></div>
    </section>
    <p v-if="backgroundFailed || mediaFailed" class="native-canvas-error" role="alert">部分画布资源未能加载，请重新载入后继续。</p>
  </div>
</template>
<style scoped>
.native-web-canvas{position:relative;width:100%;min-width:0;background:white;overflow:hidden}.native-web-logical{position:absolute;left:0;top:0;width:1280px;transform-origin:top left}.native-web-background{position:absolute;inset:0;width:100%;height:100%;pointer-events:none;user-select:none}.web-native-object{position:absolute;touch-action:none;cursor:move;outline:none}.web-native-object.is-selected{outline:2px solid #166b5c;outline-offset:2px}.web-native-object:focus-visible{outline:3px solid #245eae}.web-native-text{display:flex;flex-direction:column;box-sizing:border-box;width:100%;height:100%;white-space:pre-wrap;overflow-wrap:anywhere;user-select:none}.web-native-text[contenteditable=plaintext-only]{user-select:text;cursor:text;outline:2px solid #166b5c;background:#ffffffed}.web-native-image{display:block;width:100%;height:100%;pointer-events:none;overflow:hidden}.web-native-resize{position:absolute;right:-12px;bottom:-12px;width:24px;height:24px;border:3px solid white;border-radius:4px;background:#166b5c;cursor:nwse-resize}.is-playing{cursor:default;transition:opacity .3s ease,transform .3s ease}.is-playing.is-hidden{opacity:0;transform:translateY(8px);pointer-events:none}.native-canvas-error{position:absolute;left:12px;bottom:12px;background:#fff1dc;color:#923e25;padding:10px;font-size:12px}@media(prefers-reduced-motion:reduce){.is-playing{transition:none}}
.web-native-resize{right:calc(var(--native-handle-size,24px) / -2);bottom:calc(var(--native-handle-size,24px) / -2);width:var(--native-handle-size,24px);height:var(--native-handle-size,24px)}
.web-native-video{display:block;width:100%;height:100%;object-fit:contain;background:#000;touch-action:auto}.web-native-audio-button{position:relative;width:100%;height:100%;min-width:0;padding:0;border:0;background:transparent;cursor:pointer}.web-native-audio-button img{width:100%;height:100%;object-fit:contain}.web-native-audio-button span{position:absolute;inset:0;display:grid;place-items:center;color:white;background:#15352d9c;border-radius:8px;font-size:22px}.native-audio-tray{position:absolute;z-index:5;left:12px;right:12px;bottom:12px;max-height:45%;overflow:auto;pointer-events:none}.native-audio-controls{margin-top:8px;padding:10px 12px;background:#fff;border:1px solid #d7e0dc;border-radius:10px;box-shadow:0 4px 18px #0002;pointer-events:auto;color:#243746;font-size:12px}.native-audio-controls>div{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.native-audio-controls strong{flex:1;overflow-wrap:anywhere}.native-audio-controls audio{display:block;width:100%;height:40px;margin-top:6px}.native-audio-controls p{margin:6px 0;line-height:1.5;color:#923e25}.native-media-error{position:absolute;inset:0;display:flex;flex-wrap:wrap;align-content:center;justify-content:center;gap:12px;padding:16px;background:#fffffff0;color:#243746;font-size:20px;overflow:auto}.native-media-error p{flex-basis:100%;margin:0;text-align:center}.native-media-error button,.native-media-skip{padding:8px 14px;border:1px solid #d7e0dc;border-radius:6px;background:white;color:#243746;font:inherit;cursor:pointer}.native-media-skip{position:absolute;right:8px;top:8px;font-size:18px}.web-native-audio-button:focus-visible,.native-media-error button:focus-visible,.native-media-skip:focus-visible{outline:3px solid #245eae;outline-offset:2px}
.native-audio-controls .native-video-seek{display:flex;flex-wrap:nowrap;margin-top:4px;font-variant-numeric:tabular-nums}.native-video-seek input{flex:1;min-width:0;min-height:36px}.native-audio-controls .text-button{min-height:36px}.native-video-seek input:focus-visible{outline:3px solid #245eae;outline-offset:2px}
.native-external-video{display:block;max-height:200px;width:100%;margin-top:6px;background:#000;object-fit:contain}
.native-media-picker{position:absolute;z-index:6;top:10px;right:10px;max-width:min(280px,calc(100% - 20px));max-height:45%;overflow:auto;border:1px solid #d7e0dc;border-radius:8px;background:#fffffff0;color:#243746;font-size:12px;box-shadow:0 2px 8px #0001}.native-media-picker summary{padding:10px 12px;cursor:pointer}.native-media-picker button{display:block;width:100%;min-height:40px;border:0;border-top:1px solid #d7e0dc;background:transparent;color:inherit;text-align:left;padding:10px 12px;overflow-wrap:anywhere;font:inherit;cursor:pointer}.native-media-picker button:hover{background:#edf4f1}.native-media-picker summary:focus-visible,.native-media-picker button:focus-visible{outline:3px solid #245eae;outline-offset:-3px}
</style>
