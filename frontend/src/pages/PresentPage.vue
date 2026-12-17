<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import SlideView from '../components/SlideView.vue'
import { api, message } from '../api/client'
import type { Catalog, Doc } from '../core/types'
import { hasReveal, nextStep, previousStep } from '../core/presentation'

const route = useRoute()
const doc = ref<Doc>(), catalog = ref<Catalog>(), loading = ref(true), error = ref(''), renderError = ref('')
const index = ref(0), revealed = ref(false), controlsVisible = ref(true)
let timer: ReturnType<typeof setTimeout> | undefined
const current = computed(() => doc.value?.pages[index.value])
const canNext = computed(() => !!doc.value && (index.value < doc.value.pages.length-1 || !!current.value && hasReveal(current.value) && !revealed.value))
const canPrevious = computed(() => index.value > 0 || revealed.value)
function next() { if (!doc.value || renderError.value) return; const state=nextStep(doc.value.pages,index.value,revealed.value); index.value=state.index; revealed.value=state.revealed }
function previous() { if (!doc.value) return; const state=previousStep(doc.value.pages,index.value,revealed.value); index.value=state.index; revealed.value=state.revealed; renderError.value='' }
function showControls() { controlsVisible.value=true; clearTimeout(timer); timer=setTimeout(() => { if (!document.querySelector('.presentation-controls')?.contains(document.activeElement)) controlsVisible.value=false },3500) }
function key(event: KeyboardEvent) {
  if ((event.key===' ' || event.key==='Enter') && event.target instanceof HTMLElement && event.target.closest('button,a,input,select,textarea')) return
  if (['ArrowRight','PageDown',' ','Enter'].includes(event.key)) { event.preventDefault(); next(); showControls() }
  if (['ArrowLeft','PageUp'].includes(event.key)) { event.preventDefault(); previous(); showControls() }
}
async function load() {
  loading.value=true; error.value=''
  try {
    const document = await api<Doc>('/decks/' + route.params.id)
    const definitions = await api<Catalog>('/definitions?templateId=' + encodeURIComponent(document.spec.templateId))
    doc.value=document; catalog.value=definitions
    const requested=Number(route.query.page ?? 1)-1
    index.value=Number.isInteger(requested) ? Math.max(0,Math.min(requested,doc.value.pages.length-1)) : 0
    revealed.value=false
  } catch(cause) { error.value=message(cause) }
  finally { loading.value=false; showControls() }
}
async function fullscreen() { try { if (document.fullscreenElement) await document.exitFullscreen(); else await document.documentElement.requestFullscreen() } catch { error.value='浏览器未能进入全屏，仍可在当前窗口演示' } }
onMounted(() => { load(); window.addEventListener('keydown',key) })
onBeforeUnmount(() => { clearTimeout(timer); window.removeEventListener('keydown',key); if(document.fullscreenElement) document.exitFullscreen().catch(()=>{}) })
</script>
<template>
  <main id="main" tabindex="-1" class="presentation-shell" @pointermove="showControls" @focusin="showControls">
    <p v-if="loading" class="presentation-message" role="status">正在准备课堂演示…</p>
    <section v-else-if="!doc || !catalog" class="presentation-message"><h1>暂时无法演示课件</h1><p role="alert">{{ error }}</p><button class="primary" @click="load">重新载入</button><RouterLink :to="`/decks/${route.params.id}`">返回编辑</RouterLink></section>
    <template v-else>
      <div class="presentation-stage" aria-live="polite"><div v-if="current" class="presentation-board"><SlideView :doc="doc" :page="current" :catalog="catalog" :revealed="revealed" @failed="renderError=$event" @measured="issues=>{renderError=issues.some(i=>i.severity==='error') ? '本页存在排版问题，请返回编辑后再演示' : ''}" /></div></div>
      <nav class="presentation-controls" :class="{'controls-idle':!controlsVisible}" aria-label="课堂演示控制">
        <RouterLink :to="`/decks/${doc.docId}`" class="secondary">返回编辑</RouterLink>
        <button class="secondary" :disabled="!canPrevious" @click="previous">上一步</button>
        <span role="status">{{ index+1 }} / {{ doc.pages.length }}<span v-if="current && hasReveal(current)"> · {{ revealed ? '答案已揭示' : '等待作答' }}</span></span>
        <button class="primary" :disabled="!canNext || !!renderError" @click="next">{{ current && hasReveal(current) && !revealed ? '显示答案' : canNext ? '下一页' : '演示结束' }}</button>
        <button class="secondary" @click="fullscreen">切换全屏</button>
      </nav>
      <div v-if="renderError || error" class="presentation-error" role="alert">{{ renderError || error }}</div>
    </template>
  </main>
</template>
