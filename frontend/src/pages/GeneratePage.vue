<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ArrowLeft, Check, FileText, LoaderCircle, Paperclip, X } from '@lucide/vue'
import { api, message, post } from '../api/client'
import type { components } from '../api/generated'
import type { Diagnostic } from '../core/types'

type Job = components['schemas']['GenerationView']
type Material = components['schemas']['MaterialView']
const route = useRoute()
const router = useRouter()
const prompt = ref('')
const pageCount = ref(8)
const durationMin = ref(40)
const themeId = ref('jade')
const sourceMode = ref('supplemented')
const acceptPartial = ref(false)
const materials = ref<Material[]>([])
const config = ref<{ configured: boolean; model: string | null; maxUploadBytes: number } | null>(null)
const job = ref<Job | null>(null)
const recent = ref<Job[]>([])
const busy = ref(false)
const uploading = ref(false)
const error = ref('')
const needsReview = computed(() => materials.value.some(item => item.status === 'needs_review'))
const active = computed(() => !!job.value && ['queued', 'running', 'awaiting_confirmation'].includes(job.value.status))
const waiting = computed(() => !!job.value && ['queued', 'running'].includes(job.value.status))
const layoutIssues = computed(() => (job.value?.report?.details as { diagnostics?: Diagnostic[] } | undefined)?.diagnostics ?? [])
const canSubmit = computed(() => config.value?.configured && prompt.value.trim().length >= 8 && !busy.value && !uploading.value && !active.value && (!needsReview.value || acceptPartial.value))
const stageLabel = computed(() => {
  if (!job.value) return ''
  if (job.value.status === 'awaiting_confirmation') return '大纲已准备好，请确认'
  if (job.value.status === 'succeeded') return '课件已生成'
  if (job.value.status === 'cancelled') return '生成已取消'
  if (job.value.status === 'failed') return '生成未完成'
  if (job.value.status === 'queued') return '等待后台处理'
  return job.value.stage === 'planning' ? '正在设计教学过程与大纲' : '正在生成页面并检查排版'
})
let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let requestKey = crypto.randomUUID()
let previousInput = ''
let openVersion = 0

function schedule(id: string) {
  clearTimeout(timer)
  if (!disposed && waiting.value) timer = setTimeout(() => refresh(id), 2000)
}

async function refresh(id: string) {
  try {
    const result = await api<Job>(`/generations/${id}`)
    if (disposed || job.value?.id !== id) return
    job.value = result
    recent.value = recent.value.map(item => item.id === result.id ? result : item)
    schedule(id)
  } catch (cause) {
    if (!disposed) error.value = message(cause)
  }
}

async function openJob(id: string) {
  const version = ++openVersion
  clearTimeout(timer)
  error.value = ''
  try {
    const result = await api<Job>(`/generations/${id}`)
    if (disposed || version !== openVersion) return
    job.value = result
    prompt.value = result.request.prompt
    pageCount.value = result.request.pageCount
    durationMin.value = result.request.durationMin
    themeId.value = result.request.themeId
    sourceMode.value = result.request.sourceMode
    acceptPartial.value = result.request.acceptPartial
    const selected = await Promise.all((result.request.materialIds ?? []).map(materialId => api<Material>(`/materials/${materialId}`)))
    if (disposed || version !== openVersion) return
    materials.value = selected
    await router.replace({ path: '/generate', query: { job: id } })
    schedule(id)
  } catch (cause) { error.value = message(cause) }
}

async function submit() {
  if (!canSubmit.value) return
  busy.value = true
  error.value = ''
  const input = { prompt: prompt.value, pageCount: pageCount.value, durationMin: durationMin.value, themeId: themeId.value, templateId: 'auto', sourceMode: sourceMode.value, materialIds: materials.value.map(item => item.id), acceptPartial: acceptPartial.value }
  if (previousInput !== JSON.stringify(input)) requestKey = crypto.randomUUID()
  previousInput = JSON.stringify(input)
  try {
    job.value = await post<Job>('/generations', { ...input, idempotencyKey: requestKey })
    requestKey = crypto.randomUUID()
    previousInput = ''
    await router.replace({ path: '/generate', query: { job: job.value.id } })
    schedule(job.value.id)
    recent.value = await api<Job[]>('/generations')
  } catch (cause) { error.value = message(cause) }
  finally { busy.value = false }
}

async function action(operation: 'confirm' | 'cancel' | 'retry') {
  if (!job.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    job.value = await post<Job>(`/generations/${job.value.id}/${operation}`, operation === 'confirm' ? { planHash: job.value.planHash } : {})
    schedule(job.value.id)
  } catch (cause) { error.value = message(cause) }
  finally { busy.value = false }
}

async function upload(event: Event) {
  const element = event.target as HTMLInputElement
  const files = Array.from(element.files || [])
  if (materials.value.length + files.length > 3) { error.value = '每次最多使用 3 份资料'; element.value = ''; return }
  uploading.value = true
  error.value = ''
  try {
    for (const file of files) {
      if (file.size > (config.value?.maxUploadBytes || 10 * 1024 * 1024)) throw new Error('单个文件最大 10 MB')
      const body = new FormData()
      body.append('file', file)
      materials.value.push(await api<Material>('/materials', { method: 'POST', body }))
    }
    acceptPartial.value = false
  } catch (cause) { error.value = message(cause) }
  finally { uploading.value = false; element.value = '' }
}

function example() {
  prompt.value = "生成小学三年级的英语教学 PPT，主题为 What's your name?。创设开学认识新朋友的情境，包含句型教学、例句、师生问答、同伴练习、评价和总结。"
}

onMounted(async () => {
  try {
    const [settings, jobs] = await Promise.all([api<typeof config.value>('/generation/config'), api<Job[]>('/generations')])
    config.value = settings
    recent.value = jobs
    if (typeof route.query.job === 'string') await openJob(route.query.job)
  } catch (cause) { error.value = message(cause) }
})
onUnmounted(() => { disposed = true; clearTimeout(timer) })
</script>

<template>
  <main id="main" class="generation-main">
    <header class="generation-header">
      <RouterLink to="/" class="back-link"><ArrowLeft :size="18" aria-hidden="true" />我的课件</RouterLink>
      <h1>生成教学课件</h1>
    </header>
    <div v-if="error" class="error-banner" role="alert">{{ error }}<button v-if="job" class="text-button" @click="refresh(job.id)">重新查询任务</button></div>
    <p v-if="config && !config.configured" class="generation-warning" role="status">模型服务尚未配置。请在服务端填写 LLM_API_KEY、LLM_BASE_URL、LLM_MODEL 后重新启动。</p>
    <div class="generation-grid">
      <section class="generation-input" aria-labelledby="request-title">
        <h2 id="request-title">这节课准备教什么</h2>
        <form @submit.prevent="submit">
          <label for="teaching-request">教学需求</label>
          <textarea id="teaching-request" v-model="prompt" rows="7" minlength="8" maxlength="12000" required :disabled="active || busy" placeholder="说明学段、学科、主题，以及希望学生学会什么。" />
          <button type="button" class="text-button example-request" :disabled="active || busy" @click="example">填入三年级英语示例</button>
          <div class="generation-options">
            <div><label for="page-count">课件页数</label><input id="page-count" v-model.number="pageCount" type="number" min="4" max="20" :disabled="active || busy" required></div>
            <div><label for="lesson-duration">课堂时长（分钟）</label><input id="lesson-duration" v-model.number="durationMin" type="number" min="10" max="120" :disabled="active || busy" required></div>
            <div><label for="generation-theme">课件配色</label><select id="generation-theme" v-model="themeId" :disabled="active || busy"><option value="jade">青绿课堂</option><option value="navy">深蓝讲义</option></select></div>
          </div>
          <p class="field-help"><strong>课堂投屏</strong> · 根据学习任务自动选择版式，配色可调整。</p>
          <p class="field-help">按学生的观察、示范、练习和检查任务生成课堂页面。答案等待教师揭示，导出时按分步页呈现；不生成备注。</p>
          <label for="material-upload">参考资料（可选）</label>
          <div class="material-upload"><Paperclip :size="18" aria-hidden="true" /><input id="material-upload" type="file" accept=".docx,.pdf,.txt,.md" multiple :disabled="active || uploading || busy" @change="upload"></div>
          <p class="field-help">DOCX、文本型 PDF、TXT 或 Markdown，最多 3 份，每份 10 MB。PDF 最多 30 页，扫描文字需先转换为可提取文本。</p>
          <p v-if="uploading" class="generation-processing" role="status"><LoaderCircle :size="16" class="spin-icon" />正在上传并解析资料…</p>
          <div v-for="(material, index) in materials" :key="material.id" class="material-entry">
            <div class="material-heading"><FileText :size="16" aria-hidden="true" /><strong>{{ material.filename }}</strong><button type="button" class="icon-button" :aria-label="`移除 ${material.filename}`" :disabled="active || busy" @click="materials.splice(index, 1); acceptPartial = false"><X :size="16" /></button></div>
            <details><summary>查看解析结果与问题</summary>
              <ul v-if="material.report.issues?.length" class="material-issues"><li v-for="(issue, issueIndex) in material.report.issues" :key="issueIndex">{{ issue.location }} · {{ issue.message }}</li></ul>
              <p v-else class="field-help">原生文字已提取，请核对内容。</p>
              <div class="material-preview"><div v-for="block in material.blocks" :key="block.id"><small>{{ block.location }}</small><img v-if="block.type === 'image'" :src="`/api/assets/${block.assetId}`" :alt="`${material.filename} ${block.location} 的提取图片`"><p v-else>{{ block.text }}</p></div></div>
            </details>
          </div>
          <template v-if="materials.length">
            <label for="source-mode">资料使用方式</label><select id="source-mode" v-model="sourceMode" :disabled="active || busy"><option value="supplemented">参考资料并允许模型补充内容</option><option value="strict">知识讲解严格依据资料</option></select>
          </template>
          <label v-if="needsReview" class="checkbox-label"><input v-model="acceptPartial" type="checkbox" :disabled="active || busy">我已查看解析问题，确认本轮使用已提取内容和图片。</label>
          <button class="primary full generation-submit" type="submit" :disabled="!canSubmit"><LoaderCircle v-if="busy" :size="17" class="spin-icon" />{{ busy ? '正在提交…' : '生成教学大纲' }}</button>
        </form>
        <section v-if="recent.length" class="recent-generations" aria-label="最近生成任务"><h3>最近任务</h3><button v-for="item in recent.slice(0, 5)" :key="item.id" class="recent-generation" type="button" @click="openJob(item.id)"><span>{{ item.prompt }}</span><small>{{ item.status === 'succeeded' ? '已生成' : item.status === 'failed' ? '未完成' : item.status === 'cancelled' ? '已取消' : item.status === 'awaiting_confirmation' ? '待确认' : '处理中' }}</small></button></section>
      </section>
      <section class="generation-result" aria-labelledby="outline-title">
        <div class="generation-result-heading"><h2 id="outline-title">教学大纲</h2><span v-if="job" class="muted small">{{ job.model }}</span></div>
        <div v-if="!job" class="generation-placeholder"><FileText :size="38" aria-hidden="true" /><h3>先确定教学目标和课堂安排</h3><p>根据你的需求设计情境、讲解、活动与评价，确认大纲后生成课件页面。</p></div>
        <template v-else>
          <p class="generation-status" role="status"><LoaderCircle v-if="waiting" :size="18" class="spin-icon" /><Check v-else-if="job.status === 'succeeded'" :size="18" />{{ stageLabel }}</p>
          <p v-if="waiting" class="field-help">可以离开此页，稍后从最近任务继续查看。</p>
          <p v-if="job.status === 'failed'" class="error-message" role="alert">{{ job.report?.message || '生成失败，请检查服务或调整需求后重试。' }}</p>
          <ul v-if="job.status === 'failed' && layoutIssues.length" class="generation-layout-issues">
            <li v-for="(issue, index) in layoutIssues" :key="index">
              <strong>页面 {{ issue.pageId }} · {{ issue.elementId }}</strong>
              <p>{{ issue.message }}</p>
              <small v-if="issue.measuredHeightPx !== undefined">内容 {{ Math.ceil(issue.measuredWidthPx || 0) }} × {{ Math.ceil(issue.measuredHeightPx) }} px，可用 {{ issue.allowedWidthPx }} × {{ issue.allowedHeightPx }} px</small>
            </li>
          </ul>
          <div v-if="job.plan" class="teaching-outline">
            <h3>{{ job.plan.title }}</h3><p class="muted small">{{ job.plan.grade }} / {{ job.plan.subject }} / {{ job.plan.pages.length }} 页 / {{ job.request.durationMin }} 分钟</p>
            <h4>教学目标与评价</h4><ul><li v-for="(objective, index) in job.plan.objectives" :key="index"><strong>{{ objective.description }}</strong><p>{{ objective.assessment }}</p></li></ul>
            <h4>课堂过程</h4><ol class="teaching-stages"><li v-for="(stage, index) in job.plan.stages" :key="index"><div><strong>{{ stage.name }}</strong><span>{{ stage.durationMin }} 分钟</span></div><p>{{ stage.activities.join('；') }}</p></li></ol>
            <h4>页面安排</h4><ol class="outline-pages"><li v-for="(page, index) in job.plan.pages" :key="index"><strong>{{ page.title }}</strong><p>{{ page.studentAction ? '学生任务：' + page.studentAction : page.summary }}</p></li></ol>
          </div>
          <div class="generation-actions">
            <button v-if="job.status === 'awaiting_confirmation'" class="primary" :disabled="busy" @click="action('confirm')">确认大纲并生成课件</button>
            <button v-if="active" class="secondary" :disabled="busy" @click="action('cancel')">取消任务</button>
            <button v-if="job.status === 'failed' && job.attempt < 6" class="secondary" :disabled="busy" @click="action('retry')">重试当前任务</button>
            <RouterLink v-if="job.status === 'succeeded' && job.deckId" class="primary" :to="`/decks/${job.deckId}`">打开课件并编辑</RouterLink>
          </div>
          <p v-if="job.status === 'succeeded'" class="field-help">已通过网页排版检查。教学内容、资料引用和目标办公软件效果需核验，随后可导出 PPTX。</p>
        </template>
      </section>
    </div>
  </main>
</template>
