<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import Brand from '../components/Brand.vue'
import { ApiError, api, message, post } from '../api/client'
import type { NativeConfig, TemplateSummary } from '../api/native'
import '../native.css'

const templates = ref<TemplateSummary[]>([]), loading = ref(true), uploading = ref(false)
const error = ref(''), notice = ref(''), uploadInput = ref<HTMLInputElement>()
const maxUploadBytes = ref(50 * 1024 * 1024), pending = ref<string[]>([]), previewErrors = ref<string[]>([])
const available = computed(() => templates.value.filter(item => item.status === 'enabled').length)
const active = (item:TemplateSummary) => item.status === 'queued' || item.status === 'processing'
const labels = {queued:'等待处理',processing:'自动处理中',enabled:'可直接使用',failed:'处理失败',cancelled:'已取消'}
const stages = {queued:'等待后台处理',scanning:'解析页面和对象',binding:'自动识别用途并绑定',rendering:'渲染与最终校验',complete:'已自动完成',failed:'未完成',cancelled:'已取消'}
let disposed = false, loadSequence = 0, timer:ReturnType<typeof setTimeout> | undefined
let uploadKey = crypto.randomUUID(), fileSignature = '', controller:AbortController | undefined
function upsert(item:TemplateSummary) {
  const index = templates.value.findIndex(current => current.id === item.id)
  if (index < 0) templates.value.unshift(item)
  else templates.value[index] = item
}
function schedule() {
  if(timer)clearTimeout(timer)
  if(!disposed && templates.value.some(active))timer=setTimeout(()=>void load(),2500)
}
async function load() {
  const serial=++loadSequence
  try {
    const result=await api<TemplateSummary[]>('/templates')
    if(disposed || serial!==loadSequence)return
    templates.value=result;error.value=''
  }catch(cause){if(!disposed && serial===loadSequence)error.value=message(cause)}
  finally{if(!disposed && serial===loadSequence){loading.value=false;schedule()}}
}
async function loadConfig() {
  try {const config=await api<NativeConfig>('/native/config');if(!disposed)maxUploadBytes.value=config.maxUploadBytes}
  catch(cause){if(!disposed)error.value=message(cause)}
}
function refresh() { previewErrors.value=[];void load();void loadConfig() }
async function upload(event:Event) {
  const input=event.target as HTMLInputElement, file=input.files?.[0]
  if(!file || uploading.value)return
  if(!file.name.toLowerCase().endsWith('.pptx') || !file.size || file.size>maxUploadBytes.value) {
    error.value=`请选择非空 PPTX 文件，大小不超过 ${Math.round(maxUploadBytes.value/1048576)} MB。`;input.value='';return
  }
  const signature=JSON.stringify([file.name,file.size,file.lastModified])
  if(signature!==fileSignature){uploadKey=crypto.randomUUID();fileSignature=signature}
  uploading.value=true;error.value='';notice.value='';controller=new AbortController()
  const form=new FormData();form.append('file',file)
  try {
    const result=await api<TemplateSummary>(`/templates?idempotencyKey=${uploadKey}`,{method:'POST',body:form,signal:controller.signal})
    if(disposed)return
    loadSequence++;loading.value=false
    upsert(result);uploadKey=crypto.randomUUID();fileSignature=''
    notice.value='PPT 已上传，系统正在后台自动解析和绑定。处理完成后即可选用，无需配置。'
    schedule()
  }catch(cause){
    if(!disposed){
      error.value=controller?.signal.aborted?'已停止等待上传。服务端可能已接收文件，请刷新列表查看处理状态。':message(cause)
      if(cause instanceof ApiError && cause.code==='idempotency_conflict')uploadKey=crypto.randomUUID()
    }
  }finally{uploading.value=false;controller=undefined;input.value=''}
}
async function action(item:TemplateSummary,operation:'retry'|'cancel') {
  if(pending.value.includes(item.id))return
  pending.value.push(item.id);error.value=''
  try {
    const result=await post<TemplateSummary>(`/templates/${item.id}/${operation}`,{})
    if(!disposed){loadSequence++;loading.value=false;upsert(result);notice.value=operation==='retry'?'已重新开始自动处理。':'已取消自动处理，上传原件仍保留。';schedule()}
  }catch(cause){if(!disposed)error.value=message(cause)}
  finally{pending.value=pending.value.filter(id=>id!==item.id)}
}
onMounted(()=>{void load();void loadConfig()})
onUnmounted(()=>{disposed=true;if(timer)clearTimeout(timer);controller?.abort()})
</script>

<template>
  <div class="native-workspace">
    <header class="native-heading"><Brand/><nav aria-label="主要导航"><RouterLink to="/">我的课件</RouterLink><RouterLink to="/generate">教材备课</RouterLink><RouterLink to="/templates" aria-current="page">模板中心</RouterLink></nav></header>
    <main id="main" class="native-main">
      <div class="native-title"><div><p class="quiet-label">原生 PPTX 模板</p><h1>上传 PPT，自动变成课件模板</h1><p>系统自动解析页面、识别内容用途并完成绑定，处理成功后直接用于备课。</p></div><button class="primary" :disabled="uploading" @click="uploadInput?.click()">{{ uploading?'正在上传…':'上传 PPTX' }}</button></div>
      <input ref="uploadInput" class="visually-hidden" type="file" accept=".pptx" aria-label="上传 PPTX 模板" @change="upload">
      <div v-if="error" class="error-banner" role="alert">{{ error }}<button class="text-button" @click="refresh">刷新处理结果</button></div>
      <p v-if="notice" class="native-notice" role="status">{{ notice }}</p>
      <p v-if="uploading" class="native-notice" role="status">正在上传文件…<button class="text-button" @click="controller?.abort()">停止等待</button></p>
      <div class="native-section-heading"><h2>工作空间模板</h2><span>{{ available }} 套可用</span><button class="text-button" :disabled="loading" @click="refresh">刷新</button></div>
      <div v-if="loading" class="loading-state" role="status"><span class="spinner"/>正在读取模板…</div>
      <section v-else-if="!templates.length && !error" class="empty-state"><h2>上传一份 PPT 即可开始</h2><p>保留原生版式、固定素材和动画，内容区域由系统自动识别，无需逐页设置。</p><button class="primary" :disabled="uploading" @click="uploadInput?.click()">选择 PPTX 文件</button></section>
      <section v-else class="native-import-grid" aria-label="模板处理结果">
        <article v-for="item in templates" :key="item.id" class="native-import-card" :aria-busy="active(item)">
          <div class="native-import-preview">
            <img v-if="item.previewReady && !previewErrors.includes(item.id)" :src="`/api/templates/${item.id}/preview/${item.previewPage}`" :alt="`${item.name}的原生页面预览`" loading="lazy" @error="previewErrors.push(item.id)">
            <div v-else-if="active(item)" class="native-import-placeholder"><span class="spinner"/><span>{{ item.status==='queued'?'等待后台继续处理':stages[item.stage] }}</span></div>
            <div v-else class="native-import-placeholder"><span>{{ item.status==='failed'?'自动解析未完成':item.status==='cancelled'?'处理已取消':'预览暂时无法读取' }}</span></div>
          </div>
          <div class="native-import-content">
            <div class="native-import-status"><span class="native-badge" :class="item.status">{{ labels[item.status] }}</span><span v-if="item.pageCount">原文件 {{ item.pageCount }} 页</span></div>
            <h3>{{ item.name }}</h3>
            <template v-if="active(item)"><p role="status">{{ stages[item.stage] }}<span v-if="item.pageCount && item.stage==='binding'"> · {{ item.completedPages }} / {{ item.pageCount }} 页</span></p><progress :value="item.stage==='binding' && item.pageCount?item.completedPages:undefined" :max="item.pageCount || 1" :aria-label="`${item.name}自动处理进度`"/><p class="muted small">处理在后台继续，刷新或离开页面不会中断。</p></template>
            <p v-else-if="item.status==='enabled'">{{ item.description }}</p>
            <p v-else-if="item.error" class="native-import-error" role="alert">{{ item.error }}</p>
            <p v-else>上传原件已保留，可重试自动处理。</p>
            <div class="native-import-actions"><RouterLink v-if="item.status==='enabled'" class="primary" :to="{path:'/generate',query:{template:item.id}}">选用此模板</RouterLink><button v-else-if="active(item)" class="secondary" :disabled="pending.includes(item.id)" @click="action(item,'cancel')">{{ pending.includes(item.id)?'正在取消…':'取消处理' }}</button><button v-else class="secondary" :disabled="pending.includes(item.id)" @click="action(item,'retry')">{{ pending.includes(item.id)?'正在提交…':'重新自动解析' }}</button></div>
          </div>
        </article>
      </section>
    </main>
  </div>
</template>
