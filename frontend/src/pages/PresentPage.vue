<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import PresentationStage from '../components/PresentationStage.vue'
import { useWebDeck } from '../composables/useWebDeck'
import { useSlideAdvance } from '../composables/useSlideAdvance'
const {view,deck,page,pages,pageIndex,loading,error,load}=useWebDeck()
const stepIndex=ref(0),controlsVisible=ref(true)
const changingPage=ref(false),reverse=ref(false),automatic=ref(true)
let timer:ReturnType<typeof setTimeout>|undefined
const steps=computed(()=>Array.from(new Set((page.value?.objects??[]).map(o=>o.entranceStep).filter((value):value is number=>typeof value==='number' && value>0))).sort((a,b)=>a-b))
const displayedStep=computed(()=>stepIndex.value>0?steps.value[stepIndex.value-1]??0:0)
const canNext=computed(()=>stepIndex.value<steps.value.length || pageIndex.value<pages.value.length-1)
const canPrevious=computed(()=>stepIndex.value>0 || pageIndex.value>0)
const returnTo=computed(()=>({path:`/decks/${deck.value?.docId??''}`,query:{page:pageIndex.value+1,revision:deck.value?.revision}}))
function next(){if(changingPage.value || loading.value)return;if(stepIndex.value<steps.value.length)stepIndex.value++;else if(pageIndex.value<pages.value.length-1){reverse.value=false;pageIndex.value++;stepIndex.value=0}}
function previous(){if(changingPage.value || loading.value)return;if(stepIndex.value>0)stepIndex.value--;else if(pageIndex.value>0){reverse.value=true;pageIndex.value--;stepIndex.value=steps.value.length}}
function canvasNext(){if(stepIndex.value<steps.value.length || page.value?.transition?.advanceOnClick!==false)next();showControls()}
const hasAutomatic=computed(()=>pages.value.some(item=>item.transition?.advanceAfterMs!=null))
useSlideAdvance(
  ()=>`${deck.value?.docId}:${deck.value?.revision}:${page.value?.id}`,
  ()=>pageIndex.value<pages.value.length-1?page.value?.transition?.advanceAfterMs??null:null,
  ()=>loading.value || changingPage.value || !automatic.value,
  ()=>{if(!loading.value && !changingPage.value && automatic.value && pageIndex.value<pages.value.length-1){reverse.value=false;pageIndex.value++;stepIndex.value=0}},
)
function showControls(){controlsVisible.value=true;clearTimeout(timer);timer=setTimeout(()=>{if(!document.querySelector('.presentation-controls')?.contains(document.activeElement))controlsVisible.value=false},3500)}
function key(event:KeyboardEvent){if(event.ctrlKey||event.metaKey||event.altKey||event.target instanceof HTMLElement && event.target.closest('button,a,input,textarea,select'))return;if(['ArrowRight','PageDown',' ','Enter'].includes(event.key)){event.preventDefault();next();showControls()}if(['ArrowLeft','PageUp'].includes(event.key)){event.preventDefault();previous();showControls()}}
async function fullscreen(){try{if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen()}catch{error.value='浏览器未能进入全屏，仍可在当前窗口播放。'}}
watch(()=>[view.value?.deck.docId,view.value?.deck.revision],()=>{stepIndex.value=0;reverse.value=false;changingPage.value=false})
onMounted(()=>{window.addEventListener('keydown',key);showControls()})
onBeforeUnmount(()=>{clearTimeout(timer);window.removeEventListener('keydown',key);if(document.fullscreenElement)void document.exitFullscreen().catch(()=>undefined)})
</script>
<template>
  <main id="main" tabindex="-1" class="presentation-shell native-presentation" @pointermove="showControls" @focusin="showControls">
    <p v-if="loading && !deck" class="presentation-message" role="status">正在准备网页播放…</p>
    <section v-else-if="!deck || !view || !page" class="presentation-message"><h1>暂时无法播放课件</h1><p role="alert">{{ error }}</p><button class="primary" @click="load()">重新载入</button><RouterLink to="/">我的课件</RouterLink></section>
    <template v-else>
      <div class="presentation-stage"><div class="presentation-board" :aria-busy="changingPage" :style="{width:`min(94vw, calc((100dvh - 160px) * ${view.aspect}), calc(100cqh * ${view.aspect}))`,aspectRatio:String(view.aspect),height:'auto'}" @click="canvasNext"><PresentationStage :key="`${deck.docId}:${deck.revision}`" :page="page" :aspect="view.aspect" :step="displayedStep" :reverse="reverse" @busy="changingPage=$event"/></div></div>
      <nav class="presentation-controls" :class="{'controls-idle':!controlsVisible}" aria-label="课堂演示控制"><RouterLink :to="returnTo" class="secondary">返回编辑</RouterLink><button class="secondary" :disabled="!canPrevious || changingPage || loading" @click="previous">上一步</button><span role="status">{{ pageIndex+1 }} / {{ pages.length }}<span v-if="steps.length"> · 步骤 {{ stepIndex }} / {{ steps.length }}</span></span><button class="primary" :disabled="!canNext || changingPage || loading" @click="next">{{ stepIndex<steps.length?'下一步':canNext?'下一页':'演示结束' }}</button><button v-if="hasAutomatic" class="secondary" :aria-pressed="!automatic" @click="automatic=!automatic;showControls()">{{ automatic?'暂停自动换页':'继续自动换页' }}</button><button class="secondary" @click="fullscreen">切换全屏</button></nav>
      <p class="presentation-animation-note">浏览器按入场顺序分步显示，并近似播放页面切换；复杂切换采用淡入淡出，完整效果以下载的 PPTX 为准。</p>
      <div v-if="error" class="presentation-error" role="alert">{{ error }}</div>
    </template>
  </main>
</template>
