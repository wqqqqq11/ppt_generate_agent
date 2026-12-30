<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watchEffect } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ArrowLeft, ArrowRight, BookOpen, Check, CheckCheck, ChevronRight, FileText, Layers, LoaderCircle, Plus, RefreshCw, Settings2 } from '@lucide/vue'
import { api, message, post } from '../api/client'
import type { components } from '../api/generated'
import type { TemplateSummary } from '../api/native'

type Job = components['schemas']['GenerationView']
type MaterialTask = {id:string;pageId:string;slotId:string;kind:'image'|'audio'|'video';purpose:string;status:string;stage:string;queuePosition:number|null;remoteJobId:string|null;attempt:number;error:string|null;timings:Record<string,unknown>;fileUrl:string|null}
type Textbook = components['schemas']['TextbookView']
type Config = { configured: boolean; model: string | null; maxUploadBytes: number }
const route = useRoute()
const router = useRouter()
const catalog = ref<Textbook[]>([])
const catalogLoading = ref(true)
const catalogError = ref('')
const config = ref<Config | null>(null)
const configError = ref('')
const historyError = ref('')
const grade = ref('')
const subject = ref('')
const bookId = ref('')
const unitCode = ref('')
const customPageCount = ref<number | '' | null>(null)
const templateId = ref('')
const templateCatalog = ref<{templates:TemplateSummary[];defaultTemplateId:string}>()
const templatesLoading = ref(true)
const templatesError = ref('')
const job = ref<Job | null>(null)
const recent = ref<Job[]>([])
const busy = ref(false)
const materialTasks = ref<MaterialTask[]>([]), materialTaskError = ref(''), pendingTaskActions = ref<string[]>([])
const remoteInputs = ref<Record<string,string>>({})
const opening = ref(typeof route.query.job === 'string')
const error = ref('')
const pollingError = ref('')
const grades = computed(() => Array.from(new Map(catalog.value.map(book => [book.grade, book.gradeLabel])).entries()))
const subjects = computed(() => Array.from(new Map(catalog.value.filter(book => book.grade === grade.value).map(book => [book.subject, book.subjectLabel])).entries()))
const books = computed(() => catalog.value.filter(book => book.grade === grade.value && book.subject === subject.value))
const selectedBook = computed(() => books.value.find(book => book.id === bookId.value))
const selectedUnit = computed(() => selectedBook.value?.units.find(unit => unit.code === unitCode.value))
const active = computed(() => !!job.value && ['queued', 'running', 'awaiting_confirmation', 'awaiting_assets', 'awaiting_assembly'].includes(job.value.status))
const waiting = computed(() => !!job.value && ['queued', 'running', 'awaiting_assets','awaiting_assembly'].includes(job.value.status))
const locked = computed(() => active.value || busy.value || opening.value)
const selectedTemplate = computed(() => templateCatalog.value?.templates.find(item => item.id === templateId.value))
const minPages = computed(() => Math.min(4, selectedTemplate.value?.pageCount ?? 4))
const maxPages = computed(() => Math.max(20, selectedTemplate.value?.pageCount ?? 20))
const pageCount = computed<number | ''>({
  get: () => customPageCount.value ?? selectedTemplate.value?.pageCount ?? '',
  set: value => { customPageCount.value = value },
})
const canSubmit = computed(() => {
  const count = pageCount.value
  return !!config.value?.configured && !!selectedUnit.value?.available && !locked.value
    && !templatesLoading.value && !templatesError.value && !!selectedTemplate.value
    && !catalogLoading.value && !catalogError.value && typeof count === 'number'
    && Number.isInteger(count) && count >= minPages.value && count <= maxPages.value
})
const failedPageNumber = computed(() => {
  const index = (job.value?.report?.details as {pageIndex?: number} | undefined)?.pageIndex
  return typeof index === 'number' && Number.isInteger(index) && index >= 0 ? index + 1 : undefined
})
const planningStages = new Set(['planning', 'template-selection', 'teaching-planning', 'outline-validation', 'outline-rendering', 'outline-repair'])
const planning = computed(() => !!job.value && planningStages.has(job.value.stage))
const needsPagePlanning = computed(() => job.value?.status === 'awaiting_confirmation' && (job.value.report?.outlineTemplateValidated !== true || !!job.value.plan?.pages.some(page => !page.teaching)))
const planningProgress = computed(() => {
  const completed = job.value?.report?.completedPages
  const total = job.value?.report?.pageCount
  return planning.value && typeof completed === 'number' && typeof total === 'number' && completed > 0 ? `已完成 ${completed} / ${total} 页的模板匹配` : ''
})
const templateSequence = computed(() => {
  const value = job.value?.report?.templateSequence
  return Array.isArray(value) ? value : []
})
function templatePageLabel(index: number) {
  const value = templateSequence.value[index] as {sourcePageNumber?: unknown;cycle?: unknown} | undefined
  if (!value || typeof value.sourcePageNumber !== 'number' || !Number.isInteger(value.sourcePageNumber)) return ''
  return `模板第 ${value.sourcePageNumber} 页${typeof value.cycle === 'number' && value.cycle > 1 ? ` · 正文第 ${value.cycle} 轮复用` : ''}`
}
const repairProgress = computed(() => {
  const value = job.value?.report?.repair as {pageNumber?: unknown;regionName?: unknown;round?: unknown;maxRounds?: unknown} | undefined
  if (!value || typeof value.pageNumber !== 'number' || typeof value.round !== 'number' || typeof value.maxRounds !== 'number') return ''
  return `正在重新设计第 ${value.pageNumber} 页「${typeof value.regionName === 'string' ? value.regionName : '教学安排'}」（第 ${value.round}/${value.maxRounds} 轮）`
})
const taskTypeNames: Record<string, string> = {introduce:'主题导入',observe:'观察发现',demonstrate:'示范', 'read-aloud':'跟读',explain:'讲解',practice:'练习',discuss:'开放交流',check:'掌握检查',summarize:'总结'}
const mediaNames = {image:'图片', audio:'音频', video:'视频'}
const audioModeNames = {music:'纯音乐', song:'歌曲', speech:'朗读', dialogue:'对白'}
const materialStatus:Record<string,string> = {prepared:'待提交',submitting:'提交中',queued:'排队中',processing:'生成中',retrieving:'取回中',succeeded:'已保存',submission_unknown:'提交结果未知',blocked:'参数待确认',read_failed:'查询失败',fetch_blocked:'取回受阻',failed:'生成失败'}
const blockedMaterialStates = new Set(['submission_unknown','blocked','read_failed','fetch_blocked','failed'])
const materialBlocked = computed(() => materialTasks.value.some(item=>blockedMaterialStates.has(item.status)))
const materialUnavailable = computed(() => job.value?.status==='awaiting_assets' && job.value.report?.materialServiceConfigured===false)
const timingLabels = {submitMs:'提交',queueMs:'排队',generationMs:'生成',fetchMs:'取回'}
function elapsed(value:unknown) {return typeof value==='number' && Number.isFinite(value) && value>=0 ? `${(value/1000).toFixed(1)} 秒` : '未提供'}
function mediaState(pageIndex:number,slotId:string) {
  const task=materialTasks.value.find(item=>item.pageId===`p${pageIndex+1}` && item.slotId===slotId)
  return task ? materialStatus[task.status]??task.status : mediaPending(pageIndex,slotId)?'待生成':'已匹配本地图片'
}
const pendingMedia = computed(() => {
  const value = job.value?.report?.pendingMedia
  return Array.isArray(value) ? value.filter(item => item && typeof item.pageId === 'string' && typeof item.slotId === 'string') as {pageId:string;slotId:string}[] : []
})
const hasPendingMedia = computed(() => pendingMedia.value.length > 0)
function mediaPending(pageIndex: number, slotId: string) {return pendingMedia.value.some(item => item.pageId === `p${pageIndex + 1}` && item.slotId === slotId)}
function mediaObjectName(pageIndex: number, slotId: string, objectId: string) {
  const bindings = job.value?.report?.mediaBindings
  const match = Array.isArray(bindings) ? bindings.find(item => item && item.pageId === `p${pageIndex + 1}` && item.slotId === slotId) : undefined
  return typeof match?.objectName === 'string' ? match.objectName : `模板对象 ${objectId}`
}
const step = computed(() => !job.value || planning.value ? 1 : job.value.status === 'awaiting_confirmation' ? 2 : 3)
const stageLabel = computed(() => {
  if (!job.value) return ''
  if (job.value.status === 'awaiting_confirmation') return needsPagePlanning.value ? '大纲需重新匹配模板' : '大纲与模板已匹配，请确认教学安排'
  if (job.value.status === 'awaiting_assets') return materialUnavailable.value ? '素材需求已保存，素材服务尚未配置' : materialBlocked.value ? '部分素材需要处理，任务和进度已保存' : '正在生成和取回素材'
  if (job.value.status === 'awaiting_assembly') return '素材已保存，等待继续嵌入课件'
  if (job.value.status === 'succeeded') return '课件已生成'
  if (job.value.status === 'cancelled') return '任务已取消'
  if (job.value.status === 'failed') return '生成未完成'
  if (job.value.status === 'queued') return planning.value ? '等待按模板原顺序规划教学大纲' : '等待生成课件页面'
  if (job.value.stage === 'outline-repair' && repairProgress.value) return repairProgress.value
  const labels: Record<string, string> = {
    planning: '正在阅读教材，规划教学任务',
    'template-selection': '正在按原顺序确定模板页和复用次数',
    'teaching-planning': '正在按模板区域生成教学安排',
    'outline-validation': '正在校验区域容量、素材需求和对象绑定',
    'outline-rendering': '正在原生渲染，核对文字与模板区域',
    'outline-repair': '正在修复未匹配的教学页面',
    'material-finalization': '素材已就绪，正在嵌入音视频并核对原生排版',
  }
  return labels[job.value.stage] ?? '正在根据已确认的教学安排生成课件'
})
let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let requestKey = crypto.randomUUID()
let regenerateKey = crypto.randomUUID(), regenerationSource = ''
let resumeKey = crypto.randomUUID(), resumeSource = ''
let previousInput = ''
let openVersion = 0
let materialSerial = 0

watchEffect(() => {
  if (!grades.value.some(([id]) => id === grade.value)) grade.value = grades.value[0]?.[0] ?? ''
  if (!subjects.value.some(([id]) => id === subject.value)) subject.value = subjects.value[0]?.[0] ?? ''
  if (!books.value.some(book => book.id === bookId.value)) bookId.value = books.value.find(book => book.units.some(unit => unit.available))?.id ?? books.value[0]?.id ?? ''
  if (!selectedBook.value?.units.some(unit => unit.code === unitCode.value && (unit.available || (active.value && job.value?.request.textbook?.libraryId === bookId.value && job.value?.request.textbook?.unit === unit.code)))) unitCode.value = selectedBook.value?.units.find(unit => unit.available)?.code ?? ''
})

async function loadCatalog() {
  catalogLoading.value = true
  catalogError.value = ''
  try { const result = await api<Textbook[]>('/textbooks'); if (!disposed) { catalog.value = result; if (job.value) restore(job.value) } }
  catch (cause) { if (!disposed) catalogError.value = message(cause) }
  finally { if (!disposed) catalogLoading.value = false }
}
async function loadTemplates() {
  templatesLoading.value = true
  templatesError.value = ''
  try {
    const items = await api<TemplateSummary[]>('/templates?enabled=true')
    const result = {templates:items,defaultTemplateId:items[0]?.id ?? ''}
    if (!disposed) {
      templateCatalog.value = result
      if (!job.value) { const selected=typeof route.query.template==='string'?route.query.template:''; if(result.templates.some(item=>item.id===selected))templateId.value=selected; else if(!result.templates.some(item=>item.id===templateId.value))templateId.value=result.defaultTemplateId }
    }
  } catch (cause) { if (!disposed) templatesError.value = message(cause) }
  finally { if (!disposed) templatesLoading.value = false }
}
async function loadConfig() {
  configError.value = ''
  try { const result = await api<Config>('/generation/config'); if (!disposed) config.value = result }
  catch (cause) { if (!disposed) configError.value = message(cause) }
}
async function loadHistory() {
  historyError.value = ''
  try { const result = await api<Job[]>('/generations'); if (!disposed) recent.value = result }
  catch (cause) { if (!disposed) historyError.value = message(cause) }
}
function remember(result: Job) {
  if(job.value?.id!==result.id){materialTasks.value=[];materialTaskError.value='';remoteInputs.value={}}
  job.value = result
  recent.value = [result, ...recent.value.filter(item => item.id !== result.id)].slice(0, 20)
  const stored=result.report?.materialTasks
  if(Array.isArray(stored))materialTasks.value=stored as MaterialTask[]
  if(result.status==='awaiting_assets' || result.status==='awaiting_assembly' || Array.isArray(stored)&&stored.length)void loadMaterialTasks(result.id)
}
async function loadMaterialTasks(id:string) {
  const serial=++materialSerial, version=openVersion
  try{
    const tasks=await api<MaterialTask[]>(`/generations/${id}/materials`)
    if(disposed || serial!==materialSerial || version!==openVersion || job.value?.id!==id)return
    materialTasks.value=tasks;materialTaskError.value=''
  }catch(cause){if(!disposed && serial===materialSerial && version===openVersion && job.value?.id===id)materialTaskError.value=message(cause)}
}
async function resumeMaterial(task:MaterialTask) {
  const id=job.value?.id, version=openVersion
  if(!id || pendingTaskActions.value.includes(task.id))return
  pendingTaskActions.value.push(task.id);materialTaskError.value=''
  try{
    const tasks=await post<MaterialTask[]>(`/generations/${id}/materials/${task.id}/resume${task.status==='failed'?'?regenerate=true':''}`,{})
    if(!disposed && version===openVersion && job.value?.id===id)materialTasks.value=tasks
  }catch(cause){if(!disposed && version===openVersion && job.value?.id===id)materialTaskError.value=message(cause)}
  finally{pendingTaskActions.value=pendingTaskActions.value.filter(item=>item!==task.id)}
}
async function attachMaterial(task:MaterialTask) {
  const id=job.value?.id, version=openVersion, remoteId=(remoteInputs.value[task.id]??'').trim()
  if(!id || pendingTaskActions.value.includes(task.id))return
  if(!/^[A-Za-z0-9_-]{1,200}$/.test(remoteId)){materialTaskError.value='请填写在素材服务中确认属于本需求的任务 ID。';return}
  pendingTaskActions.value.push(task.id);materialTaskError.value=''
  try{
    const tasks=await post<MaterialTask[]>(`/generations/${id}/materials/${task.id}/attach?remoteJobId=${encodeURIComponent(remoteId)}`,{})
    if(!disposed && version===openVersion && job.value?.id===id)materialTasks.value=tasks
  }catch(cause){if(!disposed && version===openVersion && job.value?.id===id)materialTaskError.value=message(cause)}
  finally{pendingTaskActions.value=pendingTaskActions.value.filter(item=>item!==task.id)}
}
function schedule(id: string) {
  clearTimeout(timer)
  if (!disposed && waiting.value) timer = setTimeout(() => refresh(id), 2500)
}
async function refresh(id: string) {
  const version = openVersion
  try {
    const result = await api<Job>(`/generations/${id}`)
    if (disposed || job.value?.id !== id || opening.value || version !== openVersion) return
    pollingError.value = ''
    remember(result)
    schedule(id)
  } catch (cause) {
    if (!disposed && job.value?.id === id && version === openVersion) { pollingError.value = message(cause); schedule(id) }
  }
}
function restore(result: Job) {
  customPageCount.value = result.request.pageCount ?? null
  templateId.value = result.request.templateId
  const selection = result.request.textbook
  const book = catalog.value.find(item => item.id === selection?.libraryId)
  if (book && selection) { grade.value = book.grade; subject.value = book.subject; bookId.value = book.id; unitCode.value = selection.unit }
}
async function openJob(id: string) {
  if (busy.value) return
  const version = ++openVersion
  clearTimeout(timer)
  opening.value = true
  error.value = ''
  pollingError.value = ''
  try {
    const result = await api<Job>(`/generations/${id}`)
    if (disposed || version !== openVersion) return
    remember(result)
    restore(result)
    await router.replace({ path: '/generate', query: { job: id } })
  } catch (cause) { if (!disposed && version === openVersion) error.value = message(cause) }
  finally {
    if (version === openVersion) { opening.value = false; if (job.value) schedule(job.value.id) }
  }
}
async function submit() {
  if (!canSubmit.value) return
  busy.value = true
  error.value = ''
  pollingError.value = ''
  const input = { textbook: { libraryId: bookId.value, unit: unitCode.value }, pageCount: pageCount.value, templateId: templateId.value }
  if (previousInput !== JSON.stringify(input)) requestKey = crypto.randomUUID()
  previousInput = JSON.stringify(input)
  try {
    const result = await post<Job>('/generations', { ...input, idempotencyKey: requestKey })
    if (disposed) return
    remember(result)
    requestKey = crypto.randomUUID()
    previousInput = ''
    await router.replace({ path: '/generate', query: { job: result.id } })
    schedule(result.id)
  } catch (cause) { if (!disposed) error.value = message(cause) }
  finally { busy.value = false }
}
async function action(operation: 'confirm' | 'cancel' | 'retry') {
  if (!job.value || busy.value || opening.value) return
  const id = job.value.id
  ++openVersion
  clearTimeout(timer)
  busy.value = true
  error.value = ''
  try {
    const result = await post<Job>(`/generations/${id}/${operation}`, operation === 'confirm' ? { planHash: job.value.planHash } : {})
    if (disposed || job.value?.id !== id) return
    pollingError.value = ''
    remember(result)
    schedule(id)
  } catch (cause) { if (!disposed) error.value = message(cause) }
  finally { busy.value = false; if (job.value?.id === id) schedule(id) }
}
async function newGeneration() {
  if (locked.value) return
  ++openVersion
  clearTimeout(timer)
  job.value = null
  customPageCount.value = null
  if (!selectedTemplate.value) templateId.value = templateCatalog.value?.defaultTemplateId ?? ''
  materialTasks.value=[];materialTaskError.value='';remoteInputs.value={};materialSerial++
  error.value = ''
  pollingError.value = ''
  requestKey = crypto.randomUUID()
  previousInput = ''
  await router.replace({ path: '/generate' })
}
async function resumeCancelled() {
  if(!job.value || job.value.status!=='cancelled' || busy.value || opening.value)return
  const source=job.value.id,signature=`${source}:${job.value.planHash??''}`,version=++openVersion
  if(signature!==resumeSource){resumeSource=signature;resumeKey=crypto.randomUUID()}
  busy.value=true;error.value='';pollingError.value='';clearTimeout(timer)
  try{
    const result=await post<Job>(`/generations/${source}/resume`,{idempotencyKey:resumeKey,planHash:job.value.planHash})
    if(disposed || version!==openVersion || job.value?.id!==source)return
    resumeKey=crypto.randomUUID();remember(result);restore(result)
    await router.replace({path:'/generate',query:{job:result.id}})
  }catch(cause){if(!disposed && version===openVersion)error.value=message(cause)}
  finally{busy.value=false;if(job.value && version===openVersion)schedule(job.value.id)}
}
async function regenerateCurrentOutline() {
  if (!job.value?.planHash || job.value.status !== 'succeeded' || busy.value || opening.value) return
  if (!window.confirm('按当前已确认大纲创建新课件，原课件与所有人工编辑均保留。是否继续？')) return
  const source = job.value.id, signature = `${source}:${job.value.planHash}`
  if (signature !== regenerationSource) { regenerateKey = crypto.randomUUID(); regenerationSource = signature }
  busy.value = true; error.value = ''; clearTimeout(timer)
  const version = ++openVersion
  try {
    const result = await post<Job>(`/generations/${source}/regenerate`, {planHash:job.value.planHash,idempotencyKey:regenerateKey})
    if (disposed || version !== openVersion) return
    regenerateKey = crypto.randomUUID(); remember(result); restore(result)
    await router.replace({path:'/generate',query:{job:result.id}})
  } catch (cause) { if (!disposed) error.value = message(cause) }
  finally { busy.value = false; if (job.value) schedule(job.value.id) }
}
function historyTitle(item: Job) { return item.plan?.title || item.prompt.split('。')[0] || '教材课件' }
function statusName(status: string) {
  return ({ succeeded: '已生成', failed: '未完成', cancelled: '已取消', awaiting_confirmation: '待确认', awaiting_assets: '生成素材中', awaiting_assembly:'素材就绪' } as Record<string, string>)[status] ?? '进行中'
}
onMounted(async () => {
  await Promise.all([loadCatalog(), loadTemplates(), loadConfig(), loadHistory()])
  if (!disposed && typeof route.query.job === 'string') await openJob(route.query.job)
})
onUnmounted(() => { disposed = true; ++openVersion; clearTimeout(timer) })
</script>

<template>
  <main id="main" class="generation-main textbook-workspace">
    <header class="generation-header">
      <RouterLink to="/" class="back-link"><ArrowLeft :size="17" aria-hidden="true" />我的课件</RouterLink>
      <span class="generation-header-divider" aria-hidden="true" />
      <span class="generation-header-label"><BookOpen :size="18" aria-hidden="true" />教材备课</span><RouterLink class="text-button" to="/templates">模板中心</RouterLink>
      <button v-if="job && !active" type="button" class="text-button new-generation-button" :disabled="locked" @click="newGeneration"><Plus :size="16" aria-hidden="true" />新建课件</button>
    </header>
    <div class="generation-intro">
      <div><p class="generation-eyebrow">让备课从教材出发</p><h1>选好单元，开始备课</h1><p>根据单元内容规划教学大纲，确认后生成课件。</p></div>
      <ol class="generation-steps" aria-label="备课流程"><li v-for="(label, index) in ['选择教材', '确认大纲', '生成课件']" :key="label" :class="{ current: step === index + 1, done: step > index + 1 }" :aria-current="step === index + 1 ? 'step' : undefined"><span><Check v-if="step > index + 1" :size="14" aria-hidden="true" /><template v-else>{{ index + 1 }}</template></span>{{ label }}<ChevronRight v-if="index < 2" :size="14" class="step-chevron" aria-hidden="true" /></li></ol>
    </div>
    <div v-if="error" class="error-banner" role="alert">{{ error }}</div>
    <p v-if="!templatesLoading && !templatesError && !templateCatalog?.templates.length" class="generation-warning">还没有自动处理完成的模板。<RouterLink to="/templates">上传 PPTX，系统将自动解析并绑定</RouterLink></p>
    <div v-if="templatesError" class="generation-warning" role="alert">模板暂时不可用：{{ templatesError }} <button type="button" class="text-button" @click="loadTemplates">重新读取模板</button></div>
    <div v-if="configError" class="generation-warning" role="alert">生成服务状态读取失败：{{ configError }} <button type="button" class="text-button" @click="loadConfig">重新读取</button></div>
    <p v-else-if="config && !config.configured" class="generation-warning" role="status">生成服务尚未配置，请联系管理员完成服务配置后再开始备课。</p>
    <div class="generation-grid">
      <div class="generation-left-column">
        <section class="generation-input" aria-labelledby="request-title" :aria-busy="catalogLoading">
          <form @submit.prevent="submit">
            <div class="generation-panel-heading"><span class="panel-icon"><BookOpen :size="20" aria-hidden="true" /></span><div><h2 id="request-title">选择教材单元</h2><p>按当前资料库中的教材开始备课</p></div></div>
            <div v-if="catalogLoading" class="catalog-state" role="status"><LoaderCircle :size="24" class="spin-icon" aria-hidden="true" /><strong>正在读取教材目录</strong><p>即将显示可用教材与单元</p></div>
            <div v-else-if="catalogError" class="catalog-state" role="alert"><BookOpen :size="28" aria-hidden="true" /><strong>教材目录暂时无法读取</strong><p>{{ catalogError }}</p><button type="button" class="secondary" @click="loadCatalog"><RefreshCw :size="15" aria-hidden="true" />重新加载</button></div>
            <div v-else-if="!catalog.length" class="catalog-state" role="status"><BookOpen :size="28" aria-hidden="true" /><strong>还没有可用教材</strong><p>请管理员登记教材和单元信息，随后在这里选择单元。</p><button type="button" class="secondary" @click="loadCatalog"><RefreshCw :size="15" aria-hidden="true" />刷新教材目录</button></div>
            <template v-else>
              <fieldset class="textbook-fields" :disabled="locked">
                <legend class="sr-only">教材定位</legend>
                <div class="textbook-filter-row"><div><label for="textbook-grade">年级</label><select id="textbook-grade" v-model="grade"><option v-for="[id, label] in grades" :key="id" :value="id">{{ label }}</option></select></div><div><label for="textbook-subject">学科</label><select id="textbook-subject" v-model="subject"><option v-for="[id, label] in subjects" :key="id" :value="id">{{ label }}</option></select></div></div>
                <label for="textbook-book">教材与册次</label><select id="textbook-book" v-model="bookId"><option v-for="book in books" :key="book.id" :value="book.id">{{ book.volumeLabel }} · {{ book.title }}</option></select>
                <p v-if="selectedBook" class="textbook-edition">{{ selectedBook.publisher }}<span>·</span>{{ selectedBook.edition }}</p>
              </fieldset>
              <fieldset class="textbook-unit-fieldset" :disabled="locked">
                <legend>选择单元 <span>按单元组织教学内容</span></legend>
                <div class="textbook-unit-grid"><label v-for="unit in selectedBook?.units" :key="bookId + '-' + unit.code" class="textbook-unit-card" :class="{ selected: unitCode === unit.code, unavailable: !unit.available }"><input v-model="unitCode" type="radio" name="textbook-unit" :value="unit.code" :disabled="!unit.available" :aria-describedby="!unit.available ? 'reason-' + unit.code : undefined"><span class="unit-card-top"><span>UNIT {{ Number(unit.code.slice(5)) }}</span><span class="unit-radio" aria-hidden="true"><Check v-if="unitCode === unit.code" :size="12" /></span></span><strong>{{ unit.title }}</strong><small v-if="unit.available">{{ unit.imageCount ? unit.imageCount + ' 张教材配图' : '无本地配图，可生成大纲' }}</small><small v-else :id="'reason-' + unit.code">{{ unit.unavailableReason }}</small></label></div>
                <p v-if="!selectedBook?.units.some(unit => unit.available)" class="field-help unit-unavailable-note" role="status">本册暂时没有可生成的单元，请按上方提示处理。</p>
              </fieldset>
              <details class="generation-settings">
                <summary><Settings2 :size="16" aria-hidden="true" /><span>课件设置</span><small>{{ pageCount === '' ? '待设置' : pageCount + ' 页' }}</small></summary>
                <div class="generation-options">
                  <div>
                    <label for="page-count">课件页数</label>
                    <input id="page-count" v-model.number="pageCount" type="number" :min="minPages" :max="maxPages" :disabled="locked || !selectedTemplate" aria-describedby="page-count-help" required>
                    <small id="page-count-help">{{ selectedTemplate ? `默认与模板一致，可调为 ${minPages}–${maxPages} 页` : '选择模板后自动填写' }}</small>
                  </div>
                  <div>
                    <label for="generation-template">课件模板</label>
                    <select id="generation-template" v-model="templateId" :disabled="locked || templatesLoading || !!templatesError" @change="customPageCount = null">
                      <option v-if="templatesLoading" value="">正在读取模板…</option>
                      <option v-for="item in templateCatalog?.templates ?? []" :key="item.id" :value="item.id">{{ item.name }}（{{ item.pageCount }} 页）</option>
                    </select>
                    <small>{{ selectedTemplate?.description || '请选择自动处理已完成的 PPTX 模板' }}</small>
                  </div>
                </div>
              </details>
              <div v-if="selectedUnit?.available" class="lesson-selection-summary"><CheckCheck :size="16" aria-hidden="true" /><span>{{ selectedBook?.gradeLabel }}{{ selectedBook?.subjectLabel }} · {{ selectedBook?.volumeLabel }} · Unit {{ Number(unitCode.slice(5)) }}</span></div>
              <button class="primary full generation-submit" type="submit" :disabled="!canSubmit"><LoaderCircle v-if="busy" :size="17" class="spin-icon" aria-hidden="true" /><template v-else>生成教学大纲<ArrowRight :size="17" aria-hidden="true" /></template><template v-if="busy">正在提交…</template></button>
              <p class="generation-submit-help">先确认教学内容与安排，再生成 PPT。</p>
              <p v-if="active" class="field-help" role="status">当前任务正在进行，完成或取消后可以生成新课件。</p>
            </template>
          </form>
        </section>
        <section class="recent-generations" aria-labelledby="recent-title"><div class="recent-heading"><h3 id="recent-title">最近备课</h3><button type="button" class="text-button" :disabled="opening || busy" @click="loadHistory"><RefreshCw :size="13" aria-hidden="true" /><span>刷新</span></button></div><p v-if="historyError" class="field-help" role="alert">{{ historyError }}</p><p v-else-if="!recent.length" class="field-help">你的备课记录将保存在这里。</p><button v-for="item in recent.slice(0, 5)" :key="item.id" class="recent-generation" :class="{ selected: job?.id === item.id }" type="button" :disabled="busy || opening" @click="openJob(item.id)"><FileText :size="16" aria-hidden="true" /><span>{{ historyTitle(item) }}</span><small :class="'status-' + item.status">{{ statusName(item.status) }}</small><ChevronRight :size="14" aria-hidden="true" /></button></section>
      </div>
      <section class="generation-result" aria-labelledby="outline-title" :aria-busy="waiting || opening">
        <div class="generation-result-heading"><div><p class="generation-eyebrow">单元教学设计</p><h2 id="outline-title">教学大纲</h2></div></div>
        <div v-if="opening" class="generation-placeholder" role="status"><LoaderCircle :size="30" class="spin-icon" aria-hidden="true" /><h3>正在读取备课记录</h3></div>
        <div v-else-if="!job" class="generation-placeholder"><div class="outline-empty-art" aria-hidden="true"><span /><FileText :size="38" :stroke-width="1.25" /><i><Check :size="17" /></i></div><h3>先理清教学内容与安排</h3><p>选择教材单元后，系统会依据教材内容和课件页数规划学习目标与课堂活动。</p><div class="outline-empty-features"><span><BookOpen :size="15" aria-hidden="true" />教材内容有依据</span><span><Layers :size="15" aria-hidden="true" />优先使用本单元配图</span><span><CheckCheck :size="15" aria-hidden="true" />大纲确认后生成</span></div></div>
        <template v-else>
          <p class="generation-status" :class="{ 'is-failed': job.status === 'failed' || materialBlocked }" role="status"><LoaderCircle v-if="waiting && !materialBlocked && !materialUnavailable" :size="18" class="spin-icon" aria-hidden="true" /><Check v-else-if="job.status === 'succeeded'" :size="18" aria-hidden="true" />{{ stageLabel }}</p>
          <p v-if="hasPendingMedia && job.status==='awaiting_confirmation'" class="field-help">确认大纲后，将自动生成 {{ pendingMedia.length }} 项所需素材；无需逐项确认。</p>
          <p v-if="job.status==='awaiting_assets'" class="field-help">{{ job.report?.message || '素材任务在后台继续，离开页面后可从最近备课返回。' }} 取消课件任务会停止后续提交，已提交的素材仍可能完成并保留。</p>
          <section v-if="materialTasks.length" class="material-task-section" aria-label="素材生成进度"><h3>素材生成进度</h3><article v-for="task in materialTasks" :key="`${task.pageId}:${task.slotId}`" class="material-task-card"><p><strong>{{ mediaNames[task.kind] }} · {{ task.purpose }}</strong><span class="outline-media-state" role="status">{{ materialStatus[task.status]??task.status }}<template v-if="task.status==='queued' && task.queuePosition!==null"> · 排队位置 {{ task.queuePosition }}</template></span></p><p v-if="task.stage" class="small muted">{{ task.stage }}</p><dl class="material-timings"><div v-for="(label,key) in timingLabels" :key="key"><dt>{{ label }}</dt><dd>{{ elapsed(task.timings[key]) }}</dd></div></dl><p v-if="task.error" class="error-message" role="alert">{{ task.error }}</p><details v-if="task.remoteJobId"><summary>任务记录</summary><p class="small material-job-id">{{ task.remoteJobId }}</p></details><div class="material-task-actions"><a v-if="task.fileUrl" :href="task.fileUrl" class="text-button">下载素材</a><button v-if="['blocked','read_failed','fetch_blocked','failed'].includes(task.status)" type="button" class="secondary" :disabled="pendingTaskActions.includes(task.id)" @click="resumeMaterial(task)">{{ pendingTaskActions.includes(task.id)?'正在提交…':task.status==='failed'?'重新生成此素材':task.status==='fetch_blocked'?'重试取回':'恢复此任务' }}</button></div><form v-if="task.status==='submission_unknown'" class="material-attach-form" @submit.prevent="attachMaterial(task)"><p class="field-help">请先在素材服务确认原任务，再填写对应任务 ID；不会自动重复生成。</p><label :for="`remote-${task.id}-${task.pageId}-${task.slotId}`">已确认的素材任务 ID</label><input :id="`remote-${task.id}-${task.pageId}-${task.slotId}`" v-model="remoteInputs[task.id]" maxlength="200" required :disabled="pendingTaskActions.includes(task.id)" autocomplete="off"><button class="secondary" :disabled="pendingTaskActions.includes(task.id)">{{ pendingTaskActions.includes(task.id)?'正在关联…':'关联并继续查询' }}</button></form></article></section>
          <div v-if="materialTaskError" class="generation-warning" role="alert">{{ materialTaskError }}<button type="button" class="text-button" @click="loadMaterialTasks(job.id)">刷新素材任务</button></div>
          <p v-if="waiting" class="field-help">任务会在后台继续，可以稍后从「最近备课」返回。<template v-if="planningProgress">{{ planningProgress }}。</template></p>
          <div v-if="pollingError" class="generation-warning" role="alert">状态更新暂时中断，正在自动重连。<button type="button" class="text-button" @click="refresh(job.id)">立即刷新</button></div>
          <p v-if="!job.request.textbook" class="field-help">这是一条历史教学需求任务：{{ job.prompt }}</p>
          <p v-if="job.status === 'failed'" class="error-message" role="alert">{{ job.report?.message || '生成未完成，请稍后重试。' }}</p>
          <p v-if="job.status === 'failed' && failedPageNumber" class="field-help">出错页面：第 {{ failedPageNumber }} 页</p>
          <p v-if="needsPagePlanning && !waiting" class="field-help">这份大纲尚未完成模板匹配。系统将自动重新规划并校验，再提交确认。</p>
          <div v-if="job.plan && !(waiting && planning)" class="teaching-outline">
            <h3>{{ job.plan.title }}</h3><p class="outline-meta"><span>{{ job.plan.grade }} · {{ job.plan.subject }}</span><span>{{ job.plan.pages.length }} 页</span></p>
            <h4><span>01</span>教学目标与评价</h4><ul class="outline-objectives"><li v-for="(objective, index) in job.plan.objectives" :key="index"><strong>{{ objective.description }}</strong><p>{{ objective.assessment }}</p></li></ul>
            <h4><span>02</span>课堂过程</h4><ol class="teaching-stages"><li v-for="(stage, index) in job.plan.stages" :key="index"><div><strong>{{ stage.name }}</strong></div><p>{{ stage.activities.join('；') }}</p><p class="stage-assessment">评价：{{ stage.assessment }}</p></li></ol>
            <h4><span>03</span>页面安排</h4>
            <p v-if="job.plan.mediaStyle" class="outline-media-style"><strong>全课素材风格：</strong>{{ job.plan.mediaStyle }}</p>
            <ol class="outline-pages"><li v-for="(page, index) in job.plan.pages" :key="index">
              <span class="outline-page-number">{{ String(index + 1).padStart(2, '0') }}</span>
              <div><strong>{{ page.title }}</strong><p v-if="templatePageLabel(index)" class="outline-template-order">{{ templatePageLabel(index) }}</p><p>{{ page.teaching?.mainTask || page.studentAction || page.summary }}</p>
                <template v-if="page.teaching"><p class="outline-teaching-mode">{{ taskTypeNames[page.teaching.taskType] || page.teaching.taskType }} · {{ page.teaching.answerReveal ? '作答后揭示答案' : '直接展示，无答案揭示' }}</p>
                  <details class="outline-display-plan"><summary>首次显示与答案安排</summary><p>任务：{{ page.teaching.firstDisplay.prompt }}</p><p v-if="page.teaching.firstDisplay.content?.length">首次展示：{{ page.teaching.firstDisplay.content.join('；') }}</p><p v-if="page.teaching.firstDisplay.support">作答支架：{{ page.teaching.firstDisplay.support }}</p><p v-if="page.teaching.answerPlan?.length">揭示内容：{{ page.teaching.answerPlan.join('；') }}</p><p v-if="page.teaching.materials?.length">教材图片：{{ page.teaching.materials.map(item=>item.subject).join('；') }}</p></details>
                  <ul v-if="page.teaching.media?.length" class="outline-media-list" aria-label="本页素材需求"><li v-for="item in page.teaching.media" :key="item.slotId"><p><strong>{{ mediaNames[item.kind] }} · {{ item.purpose }}</strong><span class="outline-media-state">{{ mediaState(index,item.slotId) }}</span></p><p>区域：{{ mediaObjectName(index,item.slotId,item.objectId) }}</p><p>内容：{{ item.content }}</p><p>风格：{{ item.style }}</p><p v-if="item.composition">构图：{{ item.composition }}</p><p v-if="item.targetDurationSeconds">目标时长：{{ item.targetDurationSeconds }} 秒</p><p v-if="item.audioMode">音频类型：{{ audioModeNames[item.audioMode] }}</p><details v-if="item.lyrics"><summary>{{ item.audioMode === 'song' ? '查看歌词' : item.audioMode === 'dialogue' ? '查看对白脚本' : item.audioMode === 'speech' ? '查看朗读文本' : '查看音频文本' }}</summary><p class="outline-media-lyrics">{{ item.lyrics }}</p></details><p v-if="item.soundscape">环境音：{{ item.soundscape }}</p><p v-if="item.music">配乐：{{ item.music }}</p></li></ul>
                </template>
              </div>
            </li></ol>
          </div>
          <p v-if="job.status==='cancelled'" class="field-help">{{ job.report?.resumedAs?'此记录已有后续任务，可打开继续处理。':job.plan?'已生成的大纲和已有素材已保留。继续时会复用这些内容；尚未确认的大纲会先返回确认步骤。':'取消记录已保存，可继续备课并复用已有规划检查点。' }}</p>
          <div class="generation-actions"><button v-if="job.status === 'awaiting_confirmation'" class="primary" :disabled="busy" @click="action('confirm')"><LoaderCircle v-if="busy" :size="16" class="spin-icon" aria-hidden="true" /><CheckCheck v-else :size="17" aria-hidden="true" />{{ needsPagePlanning ? '重新匹配教学安排' : hasPendingMedia ? '确认大纲，生成素材' : '确认大纲，生成课件' }}</button><button v-if="active" type="button" class="secondary" :disabled="busy" @click="action('cancel')">取消任务</button><button v-if="job.status==='cancelled'" type="button" class="primary" :disabled="busy || opening" @click="resumeCancelled"><LoaderCircle v-if="busy" :size="16" class="spin-icon" aria-hidden="true"/><RefreshCw v-else :size="16" aria-hidden="true"/>{{ busy?'正在恢复…':job.report?.resumedAs?'打开继续任务':job.plan?'继续生成课件':'继续备课' }}</button><button v-if="job.status === 'failed' && job.attempt < 6" type="button" class="secondary" :disabled="busy" @click="action('retry')"><RefreshCw :size="16" aria-hidden="true" />重试当前任务</button><button v-if="job.status === 'succeeded'" type="button" class="secondary" :disabled="busy || !job.planHash" @click="regenerateCurrentOutline"><RefreshCw :size="16"/>按当前大纲重新生成</button><RouterLink v-if="job.status === 'succeeded' && job.deckId" class="primary" :to="'/decks/' + job.deckId">打开课件<ArrowRight :size="17" aria-hidden="true" /></RouterLink></div>
          <p v-if="job.status === 'succeeded'" class="field-help">原生 PPTX 已生成并完成渲染检查。请核对内容、配图、字体和动画，再下载指定修订。</p>
        </template>
      </section>
    </div>
  </main>
</template>

<style scoped>
.outline-teaching-mode{font-size:.85rem;font-weight:600}
.outline-template-order{font-size:.78rem;color:var(--muted);line-height:1.7;overflow-wrap:anywhere}
.outline-display-plan{margin-top:.4rem;font-size:.86rem}
.outline-display-plan>summary{cursor:pointer;line-height:1.6}
.outline-display-plan>summary:focus-visible{outline:2px solid currentColor;outline-offset:3px}
.outline-display-plan p{overflow-wrap:anywhere;margin:.35rem 0}
.outline-media-style{font-size:.9rem;overflow-wrap:anywhere}.outline-media-list{display:grid;gap:12px;list-style:none;margin:12px 0;padding:0;min-width:0}.outline-media-list>li{display:block;min-width:0;border:1px solid var(--line);border-radius:var(--radius);padding:12px;background:var(--paper)}.outline-media-list p{margin:.35rem 0;overflow-wrap:anywhere;font-size:.86rem}.outline-media-state{display:inline-block;margin-left:8px;color:var(--muted);font-size:.78rem}.outline-media-lyrics{white-space:pre-wrap}.outline-media-list summary{cursor:pointer}.outline-media-list summary:focus-visible{outline:2px solid currentColor;outline-offset:3px}
.material-task-section{margin:18px 0;min-width:0}.material-task-card{border:1px solid var(--line);border-radius:var(--radius);padding:14px;margin-top:12px;background:var(--paper);min-width:0;overflow-wrap:anywhere}.material-task-card p{margin:4px 0}.material-timings{display:grid;grid-template-columns:repeat(auto-fit,minmax(80px,1fr));gap:8px;margin:12px 0}.material-timings dt{color:var(--muted);font-size:12px}.material-timings dd{margin:0;font-size:13px}.material-job-id{overflow-wrap:anywhere}.material-task-actions{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px}.material-attach-form{display:grid;gap:8px;margin-top:12px}.material-attach-form input{min-width:0}.material-attach-form button{justify-self:start;max-width:100%}
</style>
