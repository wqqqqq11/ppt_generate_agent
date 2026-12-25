<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import Brand from '../components/Brand.vue'
import { ApiError, api, message, post } from '../api/client'
import type { TemplateSummary } from '../api/native'
import { deleteTemplate } from '../api/native'
import '../native.css'

const templates = ref<TemplateSummary[]>([]), loading = ref(true), uploading = ref(false)
const error = ref(''), notice = ref(''), uploadInput = ref<HTMLInputElement>()
const pending = ref<string[]>([]), previewErrors = ref<string[]>([])
const deleteDialog = ref<HTMLDialogElement>(), deleteTarget = ref<TemplateSummary>()
const deleting = ref(false), deleteError = ref('')
const deletedIds = new Set<string>()
const available = computed(() => templates.value.filter(item => item.status === 'enabled' && item.generationReady).length)
const active = (item:TemplateSummary) => item.status === 'queued' || item.status === 'processing'
const labels = {queued:'等待处理',processing:'自动处理中',enabled:'可直接使用',failed:'处理失败',cancelled:'已取消'}
const stages = {queued:'等待后台处理',scanning:'解析页面和对象',binding:'自动识别用途并绑定',rendering:'生成模板预览',complete:'已自动完成',failed:'未完成',cancelled:'已取消'}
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
    templates.value=result.filter(item=>!deletedIds.has(item.id));error.value=''
  }catch(cause){if(!disposed && serial===loadSequence)error.value=message(cause)}
  finally{if(!disposed && serial===loadSequence){loading.value=false;schedule()}}
}
function refresh() { previewErrors.value=[];void load() }
async function upload(event:Event) {
  const input=event.target as HTMLInputElement, file=input.files?.[0]
  if(!file || uploading.value)return
  if(!file.name.toLowerCase().endsWith('.pptx') || !file.size) {
    error.value='请选择非空 PPTX 文件。';input.value='';return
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
    notice.value='PPT 已上传，系统正在后台解析、绑定并准备原文件预览。'
    schedule()
  }catch(cause){
    if(!disposed){
      error.value=controller?.signal.aborted?'已停止等待上传。服务端可能已接收文件，请刷新列表查看处理状态。':message(cause)
      if(cause instanceof ApiError && ['idempotency_conflict','template_deleted'].includes(cause.code))uploadKey=crypto.randomUUID()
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
async function openDelete(item:TemplateSummary) {
  if(pending.value.includes(item.id) || deleting.value)return
  deleteTarget.value=item;deleteError.value=''
  await nextTick()
  if(!disposed)deleteDialog.value?.showModal()
}
function closeDelete() {
  if(deleting.value)return
  deleteDialog.value?.close();deleteTarget.value=undefined;deleteError.value=''
}
async function confirmDelete() {
  const item=deleteTarget.value
  if(!item || deleting.value)return
  deleting.value=true;deleteError.value=''
  try {
    await deleteTemplate(item.id)
    deletedIds.add(item.id)
    if(disposed)return
    loadSequence++;loading.value=false
    templates.value=templates.value.filter(current=>current.id!==item.id)
    previewErrors.value=previewErrors.value.filter(id=>id!==item.id)
    notice.value=`已删除模板「${item.name}」。已有课件和已创建的生成任务保留。`
    deleteDialog.value?.close();deleteTarget.value=undefined;schedule()
  }catch(cause){if(!disposed)deleteError.value=message(cause)}
  finally{deleting.value=false}
}
onMounted(()=>{void load()})
onUnmounted(()=>{disposed=true;if(timer)clearTimeout(timer);controller?.abort()})
</script>

<template>
  <div class="native-workspace">
    <header class="native-heading"><Brand/><nav aria-label="主要导航"><RouterLink to="/">我的课件</RouterLink><RouterLink to="/generate">教材备课</RouterLink><RouterLink to="/templates" aria-current="page">模板中心</RouterLink></nav></header>
    <main id="main" class="native-main">
      <div class="native-title"><div><p class="quiet-label">原生 PPTX 模板</p><h1>上传已标记的 PPTX 模板</h1><p>对象命名为「替换文字_用途」「替换图片_用途」「替换视频_用途」「替换音频_用途」或「固定_用途」。音视频须真实嵌入 PPTX；系统记录媒体、封面及播放关联，保留原生背景和动画。</p></div><button class="primary" :disabled="uploading" @click="uploadInput?.click()">{{ uploading?'正在上传…':'上传 PPTX' }}</button></div>
      <input ref="uploadInput" class="visually-hidden" type="file" accept=".pptx" aria-label="上传 PPTX 模板" @change="upload">
      <div v-if="error" class="error-banner" role="alert">{{ error }}<button class="text-button" @click="refresh">刷新处理结果</button></div>
      <p v-if="notice" class="native-notice" role="status">{{ notice }}</p>
      <p v-if="uploading" class="native-notice" role="status">正在上传文件…<button class="text-button" @click="controller?.abort()">停止等待</button></p>
      <div class="native-section-heading"><h2>工作空间模板</h2><span>{{ available }} 套可用</span><button class="text-button" :disabled="loading" @click="refresh">刷新</button></div>
      <div v-if="loading" class="loading-state" role="status"><span class="spinner"/>正在读取模板…</div>
      <section v-else-if="!templates.length && !error" class="empty-state"><h2>上传已完成对象命名的模板</h2><p>模板至少三页，首尾分别为封面和结束页，中间页统一复用；在选择窗格标记固定与替换对象，并保留正式示例内容。目录和教学内容由大纲规划安排。</p><button class="primary" :disabled="uploading" @click="uploadInput?.click()">选择 PPTX 文件</button></section>
      <section v-else class="native-import-grid" aria-label="模板处理结果">
        <article v-for="item in templates" :key="item.id" class="native-import-card" :aria-busy="active(item)">
          <div class="native-import-preview">
            <img v-if="item.previewReady && !previewErrors.includes(item.id)" :src="`/api/templates/${item.id}/preview/${item.previewPage}`" :alt="`${item.name}的原生页面预览`" loading="lazy" @error="previewErrors.push(item.id)">
            <div v-else-if="active(item)" class="native-import-placeholder"><span class="spinner"/><span>{{ item.status==='queued'?'等待后台继续处理':stages[item.stage] }}</span></div>
            <div v-else class="native-import-placeholder"><span>{{ item.status==='failed'?'自动解析未完成':item.status==='cancelled'?'处理已取消':'预览暂时无法读取' }}</span></div>
          </div>
          <div class="native-import-content">
            <div class="native-import-status"><span class="native-badge" :class="item.status">{{ item.status==='enabled' && !item.generationReady?'需重新解析':labels[item.status] }}</span><span v-if="item.pageCount">原文件 {{ item.pageCount }} 页</span></div>
            <h3>{{ item.name }}</h3>
            <template v-if="active(item)"><p role="status">{{ stages[item.stage] }}<span v-if="item.pageCount && item.stage==='binding'"> · {{ item.completedPages }} / {{ item.pageCount }} 页</span></p><progress :value="item.stage==='binding' && item.pageCount?item.completedPages:undefined" :max="item.pageCount || 1" :aria-label="`${item.name}自动处理进度`"/><p class="muted small">处理在后台继续，刷新或离开页面不会中断。</p></template>
            <p v-else-if="item.status==='enabled'">{{ item.description }}</p>
            <p v-else-if="item.error" class="native-import-error" role="alert">{{ item.error }}</p>
            <p v-else>上传原件已保留，可重试自动处理。</p>
            <div class="native-import-actions"><RouterLink v-if="item.status==='enabled' && item.generationReady" class="primary" :to="{path:'/generate',query:{template:item.id}}">选用此模板</RouterLink><button v-else-if="item.status==='enabled'" class="secondary" :disabled="uploading || deleting" @click="uploadInput?.click()">重新上传解析</button><button v-else-if="active(item)" class="secondary" :disabled="pending.includes(item.id) || deleting" @click="action(item,'cancel')">{{ pending.includes(item.id)?'正在取消…':'取消处理' }}</button><button v-else class="secondary" :disabled="pending.includes(item.id) || deleting" @click="action(item,'retry')">{{ pending.includes(item.id)?'正在提交…':'重新自动解析' }}</button><button class="native-delete-button" :disabled="pending.includes(item.id) || deleting" :aria-label="`删除模板${item.name}`" @click="openDelete(item)">删除</button></div>
          </div>
        </article>
      </section>
    </main>
    <dialog ref="deleteDialog" class="native-delete-dialog" aria-labelledby="delete-title" aria-describedby="delete-description" :aria-busy="deleting" @cancel.prevent="closeDelete" @close="deleteTarget=undefined">
      <h2 id="delete-title">删除课件模板</h2>
      <p id="delete-description">删除「{{ deleteTarget?.name }}」后，它将从模板中心移除，无法再用于新建课件。正在进行的模板解析会停止；已有课件和已创建的生成任务保留。</p>
      <p v-if="deleteError" class="native-import-error" role="alert">{{ deleteError }}</p>
      <div class="native-delete-dialog-actions"><button class="secondary" :disabled="deleting" autofocus @click="closeDelete">保留模板</button><button class="native-delete-button native-delete-confirm" :disabled="deleting" @click="confirmDelete">{{ deleting?'正在删除…':'删除模板' }}</button></div>
      <p v-if="deleting" role="status">正在删除，请稍候…</p>
    </dialog>
  </div>
</template>
