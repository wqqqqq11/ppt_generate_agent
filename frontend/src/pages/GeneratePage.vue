<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watchEffect } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ArrowLeft, ArrowRight, BookOpen, Check, CheckCheck, ChevronRight, FileText, Layers, LoaderCircle, Plus, RefreshCw, Settings2 } from '@lucide/vue'
import { api, message, post } from '../api/client'
import type { components } from '../api/generated'
import type { TemplateSummary } from '../api/native'

type Job = components['schemas']['GenerationView']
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
const pageCount = ref(8)
const templateId = ref('')
const templateCatalog = ref<{templates:TemplateSummary[];defaultTemplateId:string}>()
const templatesLoading = ref(true)
const templatesError = ref('')
const job = ref<Job | null>(null)
const recent = ref<Job[]>([])
const busy = ref(false)
const opening = ref(typeof route.query.job === 'string')
const error = ref('')
const pollingError = ref('')
const grades = computed(() => Array.from(new Map(catalog.value.map(book => [book.grade, book.gradeLabel])).entries()))
const subjects = computed(() => Array.from(new Map(catalog.value.filter(book => book.grade === grade.value).map(book => [book.subject, book.subjectLabel])).entries()))
const books = computed(() => catalog.value.filter(book => book.grade === grade.value && book.subject === subject.value))
const selectedBook = computed(() => books.value.find(book => book.id === bookId.value))
const selectedUnit = computed(() => selectedBook.value?.units.find(unit => unit.code === unitCode.value))
const active = computed(() => !!job.value && ['queued', 'running', 'awaiting_confirmation'].includes(job.value.status))
const waiting = computed(() => !!job.value && ['queued', 'running'].includes(job.value.status))
const locked = computed(() => active.value || busy.value || opening.value)
const canSubmit = computed(() => !!config.value?.configured && !!selectedUnit.value?.available && !locked.value && !templatesLoading.value && !templatesError.value && !!templateCatalog.value?.templates.some(item => item.id === templateId.value) && !catalogLoading.value && !catalogError.value && Number.isInteger(pageCount.value) && pageCount.value >= 4 && pageCount.value <= 20)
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
const step = computed(() => !job.value || planning.value ? 1 : job.value.status === 'awaiting_confirmation' ? 2 : 3)
const stageLabel = computed(() => {
  if (!job.value) return ''
  if (job.value.status === 'awaiting_confirmation') return needsPagePlanning.value ? '大纲需重新匹配模板' : '大纲与模板已匹配，请确认教学安排'
  if (job.value.status === 'succeeded') return '课件已生成'
  if (job.value.status === 'cancelled') return '任务已取消'
  if (job.value.status === 'failed') return '生成未完成'
  if (job.value.status === 'queued') return planning.value ? '等待按模板原顺序规划教学大纲' : '等待生成课件页面'
  if (job.value.stage === 'outline-repair' && repairProgress.value) return repairProgress.value
  const labels: Record<string, string> = {
    planning: '正在阅读教材，规划教学任务',
    'template-selection': '正在按原顺序确定模板页和复用次数',
    'teaching-planning': '正在按模板区域生成教学安排',
    'outline-validation': '正在校验区域容量和教材配图',
    'outline-rendering': '正在原生渲染，核对文字边界和图片显示',
    'outline-repair': '正在修复未匹配的教学页面',
  }
  return labels[job.value.stage] ?? '正在根据已确认的教学安排生成课件'
})
let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let requestKey = crypto.randomUUID()
let regenerateKey = crypto.randomUUID(), regenerationSource = ''
let previousInput = ''
let openVersion = 0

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
  job.value = result
  recent.value = [result, ...recent.value.filter(item => item.id !== result.id)].slice(0, 20)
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
  pageCount.value = result.request.pageCount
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
  error.value = ''
  pollingError.value = ''
  requestKey = crypto.randomUUID()
  previousInput = ''
  await router.replace({ path: '/generate' })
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
  return ({ succeeded: '已生成', failed: '未完成', cancelled: '已取消', awaiting_confirmation: '待确认' } as Record<string, string>)[status] ?? '进行中'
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
            <div v-else-if="!catalog.length" class="catalog-state" role="status"><BookOpen :size="28" aria-hidden="true" /><strong>还没有可用教材</strong><p>请管理员登记教材并完成图片素材入库，随后在这里选择单元。</p><button type="button" class="secondary" @click="loadCatalog"><RefreshCw :size="15" aria-hidden="true" />刷新教材目录</button></div>
            <template v-else>
              <fieldset class="textbook-fields" :disabled="locked">
                <legend class="sr-only">教材定位</legend>
                <div class="textbook-filter-row"><div><label for="textbook-grade">年级</label><select id="textbook-grade" v-model="grade"><option v-for="[id, label] in grades" :key="id" :value="id">{{ label }}</option></select></div><div><label for="textbook-subject">学科</label><select id="textbook-subject" v-model="subject"><option v-for="[id, label] in subjects" :key="id" :value="id">{{ label }}</option></select></div></div>
                <label for="textbook-book">教材与册次</label><select id="textbook-book" v-model="bookId"><option v-for="book in books" :key="book.id" :value="book.id">{{ book.volumeLabel }} · {{ book.title }}</option></select>
                <p v-if="selectedBook" class="textbook-edition">{{ selectedBook.publisher }}<span>·</span>{{ selectedBook.edition }}</p>
              </fieldset>
              <fieldset class="textbook-unit-fieldset" :disabled="locked">
                <legend>选择单元 <span>按单元组织教学内容</span></legend>
                <div class="textbook-unit-grid"><label v-for="unit in selectedBook?.units" :key="bookId + '-' + unit.code" class="textbook-unit-card" :class="{ selected: unitCode === unit.code, unavailable: !unit.available }"><input v-model="unitCode" type="radio" name="textbook-unit" :value="unit.code" :disabled="!unit.available" :aria-describedby="!unit.available ? 'reason-' + unit.code : undefined"><span class="unit-card-top"><span>UNIT {{ Number(unit.code.slice(5)) }}</span><span class="unit-radio" aria-hidden="true"><Check v-if="unitCode === unit.code" :size="12" /></span></span><strong>{{ unit.title }}</strong><small v-if="unit.available">{{ unit.imageCount }} 张教材配图</small><small v-else :id="'reason-' + unit.code">{{ unit.unavailableReason }}</small></label></div>
                <p v-if="!selectedBook?.units.some(unit => unit.available)" class="field-help unit-unavailable-note" role="status">本册暂时没有可生成的单元，请按上方提示补齐资料或完成入库。</p>
              </fieldset>
              <details class="generation-settings"><summary><Settings2 :size="16" aria-hidden="true" /><span>课件设置</span><small>{{ pageCount }} 页</small></summary><div class="generation-options"><div><label for="page-count">课件页数</label><input id="page-count" v-model.number="pageCount" type="number" min="4" max="20" :disabled="locked" required><small>4–20 个逻辑页面</small></div><div><label for="generation-template">课件模板</label><select id="generation-template" v-model="templateId" :disabled="locked || templatesLoading || !!templatesError"><option v-if="templatesLoading" value="">正在读取模板…</option><option v-for="item in templateCatalog?.templates ?? []" :key="item.id" :value="item.id">{{ item.name }}</option></select><small>{{ templateCatalog?.templates.find(item => item.id === templateId)?.description || '请选择自动处理已完成的 PPTX 模板' }}</small></div></div></details>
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
        <div v-else-if="!job" class="generation-placeholder"><div class="outline-empty-art" aria-hidden="true"><span /><FileText :size="38" :stroke-width="1.25" /><i><Check :size="17" /></i></div><h3>先理清教学内容与安排</h3><p>选择教材单元后，系统会依据教材内容和课件页数规划学习目标与课堂活动。</p><div class="outline-empty-features"><span><BookOpen :size="15" aria-hidden="true" />教材内容有依据</span><span><Layers :size="15" aria-hidden="true" />配图限定本单元</span><span><CheckCheck :size="15" aria-hidden="true" />大纲确认后生成</span></div></div>
        <template v-else>
          <p class="generation-status" :class="{ 'is-failed': job.status === 'failed' }" role="status"><LoaderCircle v-if="waiting" :size="18" class="spin-icon" aria-hidden="true" /><Check v-else-if="job.status === 'succeeded'" :size="18" aria-hidden="true" />{{ stageLabel }}</p>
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
            <ol class="outline-pages"><li v-for="(page, index) in job.plan.pages" :key="index">
              <span class="outline-page-number">{{ String(index + 1).padStart(2, '0') }}</span>
              <div><strong>{{ page.title }}</strong><p v-if="templatePageLabel(index)" class="outline-template-order">{{ templatePageLabel(index) }}</p><p>{{ page.teaching?.mainTask || page.studentAction || page.summary }}</p>
                <template v-if="page.teaching"><p class="outline-teaching-mode">{{ taskTypeNames[page.teaching.taskType] || page.teaching.taskType }} · {{ page.teaching.answerReveal ? '作答后揭示答案' : '直接展示，无答案揭示' }}</p>
                  <details class="outline-display-plan"><summary>首次显示与答案安排</summary><p>任务：{{ page.teaching.firstDisplay.prompt }}</p><p v-if="page.teaching.firstDisplay.content?.length">首次展示：{{ page.teaching.firstDisplay.content.join('；') }}</p><p v-if="page.teaching.firstDisplay.support">作答支架：{{ page.teaching.firstDisplay.support }}</p><p v-if="page.teaching.answerPlan?.length">揭示内容：{{ page.teaching.answerPlan.join('；') }}</p><p v-if="page.teaching.materials?.length">教材图片：{{ page.teaching.materials.map(item=>item.subject).join('；') }}</p></details>
                </template>
              </div>
            </li></ol>
          </div>
          <div class="generation-actions"><button v-if="job.status === 'awaiting_confirmation'" class="primary" :disabled="busy" @click="action('confirm')"><LoaderCircle v-if="busy" :size="16" class="spin-icon" aria-hidden="true" /><CheckCheck v-else :size="17" aria-hidden="true" />{{ needsPagePlanning ? '重新匹配教学安排' : '确认大纲，生成课件' }}</button><button v-if="active" type="button" class="secondary" :disabled="busy" @click="action('cancel')">取消任务</button><button v-if="job.status === 'failed' && job.attempt < 6" type="button" class="secondary" :disabled="busy" @click="action('retry')"><RefreshCw :size="16" aria-hidden="true" />重试当前任务</button><button v-if="job.status === 'succeeded'" type="button" class="secondary" :disabled="busy || !job.planHash" @click="regenerateCurrentOutline"><RefreshCw :size="16"/>按当前大纲重新生成</button><RouterLink v-if="job.status === 'succeeded' && job.deckId" class="primary" :to="'/decks/' + job.deckId">打开课件<ArrowRight :size="17" aria-hidden="true" /></RouterLink></div>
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
</style>
