<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, nextTick, watch } from 'vue'
import { useRoute, useRouter, RouterLink, onBeforeRouteLeave } from 'vue-router'
import { ChevronLeft, ChevronRight, Check, Save, Download, History, FileText, AlertTriangle, X, RefreshCw } from '@lucide/vue'
import SlideView from '../components/SlideView.vue'
import EditableSlide from '../components/EditableSlide.vue'
import { applyEditorOperations, textBlocks } from '../core/editing'
import { resolveSlot } from '../core/layout'
import { hasReveal, slideCount } from '../core/presentation'
import { api, ApiError, message, post } from '../api/client'
import type { Catalog, Doc, ExportJob, HistoryEntry, Operation, Diagnostic, Frame } from '../core/types'
import type { components } from '../api/generated'
const route = useRoute()
const router = useRouter()
const doc = ref<Doc>(), catalog = ref<Catalog>(), loading = ref(true), saving = ref(false), error = ref(''), notice = ref('')
const pageIndex = ref(0), panel = ref<'content'|'history'>('content')
const titleDraft = ref(''), notesDraft = ref(''), textDraft = ref<Record<string,string>>({}), history = ref<HistoryEntry[]>([])
const diagnostics = ref<Diagnostic[]>([]), renderError = ref('')
const exporting = ref(false), exportError = ref(''), acceptLossy = ref(false), job = ref<ExportJob>()
const exportDialog = ref<HTMLDialogElement>(), exportBusy = ref(false)
let pendingCommand: { operations: string; key: string; base: number } | undefined
let addedBlockIds = new Map<string, string>()
let exportKey = crypto.randomUUID(), timer: ReturnType<typeof setTimeout> | undefined, disposed = false
const staged = ref<Operation[]>([]), selectedId = ref(''), editing = ref(false)
const canvasEditor = ref<InstanceType<typeof EditableSlide>>()
const library = ref<components['schemas']['ImageAssetView'][]>([]), imageChoice = ref(''), uploading = ref(false)
const localUndo = ref<string[]>([]), localRedo = ref<string[]>([]), savedUndo = ref<number[]>([]), savedRedo = ref<number[]>([])
const editedDoc = computed(() => doc.value ? applyEditorOperations(doc.value, staged.value) : undefined)
const currentPage = computed(() => editedDoc.value?.pages[pageIndex.value])
const selectedElement = computed(() => currentPage.value?.elements.find(e => e.id === selectedId.value))
const revealed = ref(false)
const presentationCount = computed(() => doc.value ? slideCount(doc.value.pages) : 0)
watch(selectedElement, element => { if (element?.visibility === 'answer') revealed.value = true; else if (element?.visibility === 'question') revealed.value = false })
const selectedSlot = computed(() => selectedElement.value && currentPage.value && catalog.value && doc.value ? resolveSlot(currentPage.value, selectedElement.value, catalog.value, doc.value.spec.themeRef.id) : undefined)
const previewDoc = computed(() => {
  if (!editedDoc.value) return undefined
  const result: Doc = JSON.parse(JSON.stringify(editedDoc.value))
  for (const element of result.pages[pageIndex.value]?.elements ?? []) if (element.type === 'text' && textDraft.value[element.id] !== undefined) element.blocks = textBlocks(element, textDraft.value[element.id]!)
  for (const element of result.pages[pageIndex.value]?.elements ?? []) if (element.type === 'image' && staged.value.some(op => op.op === 'replaceImage' && op.elementId === element.id)) element.alt = library.value.find(item => item.asset.id === element.assetId)?.label ?? element.alt
  return result
})
function draftState() { return JSON.stringify({ staged: staged.value, texts: textDraft.value, title: titleDraft.value, notes: notesDraft.value }) }
function checkpoint() { localUndo.value.push(draftState()); if (localUndo.value.length > 100) localUndo.value.shift(); localRedo.value = [] }
function setDraftState(value: string) { const state = JSON.parse(value); staged.value = state.staged; textDraft.value = state.texts; titleDraft.value = state.title; notesDraft.value = state.notes }
function stage(operation: Operation) { if (saving.value) return; checkpoint(); staged.value.push(operation); renderError.value = '' }
function setFrame(id: string, frame: Frame) { stage({ op: 'setFrameOverride', elementId: id, frame }) }
function editText(id: string, text: string) { if (text.length > 12000 || text.split('\n').length > 30) { error.value = '文字过长，请减少段落或拆分文本框'; return }; checkpoint(); textDraft.value = { ...textDraft.value, [id]: text } }
function changeFrame(key: keyof Frame, event: Event) { if (!selectedElement.value || !selectedSlot.value) return; const value = Number((event.target as HTMLInputElement).value); if (!Number.isFinite(value)) return; const frame = { ...selectedSlot.value.frame, [key]: value }; if (frame.x < 0 || frame.y < 0 || frame.w <= 0 || frame.h <= 0 || frame.x > 1280 || frame.y > 720 || frame.w > 1280 || frame.h > 720) { error.value = '位置或尺寸超出允许范围'; return }; setFrame(selectedElement.value.id, frame) }
function addText() {
  if (!currentPage.value) return
  const id = crypto.randomUUID().replaceAll('-', '')
  stage({ op: 'insertElement', pageId: currentPage.value.id, element: { id, visibility: 'always', locked: false, origin: 'manual', lastEditedBy: 'user', citationIds: [], type: 'text', role: 'body', slotId: null, frameOverride: { x: 140, y: 180, w: 480, h: 120 }, blocks: [{ id: id + '_b', type: 'paragraph', runs: [{ text: '双击输入文字', tone: 'default', bold: false, italic: false, underline: false }] }] } })
  textDraft.value[id] = '双击输入文字'; selectedId.value = id
}
function useImage(replace = false) {
  const item = library.value.find(item => item.asset.id === imageChoice.value)
  if (!item || !currentPage.value) return
  if (replace && selectedElement.value?.type === 'image') stage({ op: 'replaceImage', elementId: selectedElement.value.id, assetId: item.asset.id })
  else { const id = crypto.randomUUID().replaceAll('-', ''); stage({ op: 'insertElement', pageId: currentPage.value.id, element: { id, visibility: 'always', locked: false, origin: 'manual', lastEditedBy: 'user', citationIds: [], purpose: 'instructional', type: 'image', role: 'image', slotId: null, frameOverride: { x: 760, y: 200, w: 360, h: 300 }, assetId: item.asset.id, alt: item.label } }); selectedId.value = id }
}
async function uploadImage(event: Event) {
  const input = event.target as HTMLInputElement, file = input.files?.[0]
  if (!file) return
  uploading.value = true
  try { const body = new FormData(); body.append('file', file); const item = await api<components['schemas']['ImageAssetView']>('/images', { method: 'POST', body }); library.value = [item, ...library.value.filter(a => a.asset.id !== item.asset.id)]; imageChoice.value = item.asset.id; notice.value = '图片已上传，可插入或替换选中的图片' }
  catch (cause) { error.value = message(cause) }
  finally { uploading.value = false; input.value = '' }
}
function changeLayer(direction: number) {
  if (!currentPage.value || !selectedElement.value) return
  const ids = currentPage.value.elements.map(e => e.id), index = ids.indexOf(selectedId.value), target = index + direction
  if (target < 0 || target >= ids.length) return
  ;[ids[index], ids[target]] = [ids[target]!, ids[index]!]
  stage({ op: 'reorderElements', pageId: currentPage.value.id, elementIds: ids })
}
function changeCrop(key: 'x'|'y'|'w'|'h', event: Event) {
  if (selectedElement.value?.type !== 'image') return
  const crop = { ...(selectedElement.value.crop ?? { x: 0, y: 0, w: 1, h: 1 }), [key]: Number((event.target as HTMLInputElement).value) / 100 }
  if (!Object.values(crop).every(Number.isFinite) || crop.x < 0 || crop.y < 0 || crop.w <= 0 || crop.h <= 0 || crop.x + crop.w > 1.000001 || crop.y + crop.h > 1.000001) { error.value = '裁剪区域必须在原图内，起点与宽高之和不能超过 100%'; return }
  stage({ op: 'setImageCrop', elementId: selectedElement.value.id, crop })
}
async function undo() {
  canvasEditor.value?.finishText(); await nextTick()
  if (localUndo.value.length) { localRedo.value.push(draftState()); setDraftState(localUndo.value.pop()!); return }
  const revision = savedUndo.value.at(-1)
  if (revision !== undefined && doc.value) { const before = doc.value.revision; if (await commit([{ op: 'restoreRevision', revision }], '撤销编辑', false)) { savedUndo.value.pop(); savedRedo.value.push(before) } }
}
async function redo() {
  if (localRedo.value.length) { localUndo.value.push(draftState()); setDraftState(localRedo.value.pop()!); return }
  const revision = savedRedo.value.at(-1)
  if (revision !== undefined && doc.value) { const before = doc.value.revision; if (await commit([{ op: 'restoreRevision', revision }], '重做编辑', false)) { savedRedo.value.pop(); savedUndo.value.push(before) } }
}
const isGenerated = computed(() => doc.value?.pages.some(page => page.elements.some(element => element.origin === 'generated')))
const pageCitations = computed(() => doc.value?.citations.filter(citation => currentPage.value?.elements.some(element => element.id === citation.elementId)) || [])
const textElements = computed(() => currentPage.value?.elements.filter(e => e.type === 'text') || [])
const dirty = computed(() => !!doc.value && (editing.value || staged.value.length > 0 || titleDraft.value !== doc.value.title || notesDraft.value !== currentPage.value?.notes || textElements.value.some(e => e.type === 'text' && textDraft.value[e.id] !== e.blocks.map(b => b.runs.map(r => r.text).join('')).join('\n'))))
const inProgress = computed(() => job.value && ['queued','running'].includes(job.value.status))
function resetDraft() {
  revealed.value = false
  staged.value = []; localUndo.value = []; localRedo.value = []; selectedId.value = ''; editing.value = false
  if (!doc.value || !currentPage.value) return
  titleDraft.value = doc.value.title; notesDraft.value = currentPage.value.notes
  textDraft.value = Object.fromEntries(textElements.value.map(e => [e.id, e.type === 'text' ? e.blocks.map(b => b.runs.map(r => r.text).join('')).join('\n') : '']))
  diagnostics.value = []; renderError.value = ''
  addedBlockIds.clear()
}
function mayDiscard() { return !dirty.value || window.confirm('有未保存的修改。放弃这些修改并继续？') }
async function load() {
  loading.value = true; error.value = ''
  try {
    const [document, definitions] = await Promise.all([api<Doc>(`/decks/${route.params.id}`), api<Catalog>('/definitions')])
    doc.value = document; catalog.value = definitions; pageIndex.value = Math.min(pageIndex.value, document.pages.length - 1); resetDraft()
    await loadHistory()
    library.value = await api('/asset-library'); imageChoice.value = library.value[0]?.asset.id ?? ''
    const jobs = await api<ExportJob[]>(`/decks/${document.docId}/exports`)
    job.value = jobs[0]
  } catch (cause) { error.value = message(cause) }
  finally { loading.value = false; await nextTick(); document.querySelector<HTMLElement>('#main')?.focus() }
}
async function loadHistory() { if (doc.value) history.value = await api(`/decks/${doc.value.docId}/history`) }
function switchPage(index: number) { if (index < 0 || index >= (doc.value?.pages.length || 0) || index === pageIndex.value || !mayDiscard()) return; pageIndex.value = index; resetDraft() }
async function commit(operations: Operation[], reason: string, track = true) {
  if (!doc.value || saving.value) return false
  saving.value = true; error.value = ''; notice.value = ''
  const serialized = JSON.stringify(operations)
  if (!pendingCommand || pendingCommand.operations !== serialized || pendingCommand.base !== doc.value.revision) pendingCommand = { operations: serialized, key: crypto.randomUUID(), base: doc.value.revision }
  try {
    const before = doc.value.revision
    const selected = selectedId.value
    doc.value = await post<Doc>(`/decks/${doc.value.docId}/commands`, { baseRevision: pendingCommand.base, idempotencyKey: pendingCommand.key, reason, operations })
    pendingCommand = undefined; resetDraft(); notice.value = `已保存到修订 ${doc.value.revision}`
    selectedId.value = currentPage.value?.elements.some(e => e.id === selected) ? selected : ''
    if (track) { savedUndo.value.push(before); savedRedo.value = [] }
    try { await loadHistory() } catch { notice.value += '，修改记录暂时无法刷新' }
    return true
  } catch (cause) {
    error.value = message(cause)
    if (cause instanceof ApiError && cause.code === 'revision_conflict') error.value += '。请先复制需要保留的输入，再重新载入。'
    return false
  } finally { saving.value = false }
}
async function save() {
  canvasEditor.value?.finishText(); await nextTick()
  if (!doc.value || !currentPage.value || !dirty.value) return
  const protection = new Map(staged.value.filter(op => op.op === 'setElementProtection').map(op => [op.elementId, op]))
  const unlocks = new Map(staged.value.filter((op): op is Extract<Operation, {op:'setElementProtection'}> => op.op === 'setElementProtection' && !op.locked).map(op => [op.elementId, op]))
  const operations: Operation[] = [...unlocks.values(), ...staged.value.filter(op => op.op !== 'setElementProtection')]
  if (titleDraft.value !== doc.value.title) operations.push({ op: 'renameDeck', title: titleDraft.value })
  for (const element of textElements.value) {
    if (element.type !== 'text') continue
    const value = textDraft.value[element.id] || ''
    if (value === element.blocks.map(b => b.runs.map(r => r.text).join('')).join('\n')) continue
    operations.push({ op: 'replaceText', elementId: element.id, blocks: value.split('\n').map((text, index) => {
      const previous = element.blocks[index]
      const key = `${element.id}-${index}`
      if (!previous && !addedBlockIds.has(key)) addedBlockIds.set(key, crypto.randomUUID().replaceAll('-',''))
      return { id: previous?.id || addedBlockIds.get(key)!, type: previous?.type || 'paragraph', runs: previous && previous.runs.map(r => r.text).join('') === text ? previous.runs : [{ text, bold: false, italic: false, underline: false, tone: 'default' }] }
    }) })
  }
  if (notesDraft.value !== currentPage.value.notes) operations.push({ op: 'setNotes', pageId: currentPage.value.id, notes: notesDraft.value })
  operations.push(...[...protection.values()].filter(op => op.locked))
  await commit(operations, `修改第 ${pageIndex.value + 1} 页内容`)
}
async function changeTheme(event: Event) {
  const target = event.target as HTMLSelectElement
  const theme = target.value as 'jade'|'navy'
  if (!mayDiscard()) { target.value = doc.value!.spec.themeRef.id; return }
  await commit([{ op: 'changeTheme', themeId: theme }], '切换课件主题')
  target.value = doc.value!.spec.themeRef.id
}
async function restore(revision: number) {
  if (!mayDiscard() || !window.confirm(`将修订 ${revision} 的内容恢复为新的修订？现有历史会保留。`)) return
  await commit([{ op: 'restoreRevision', revision }], `恢复修订 ${revision}`)
}
function stopPolling() { if (timer) clearTimeout(timer); timer = undefined }
async function poll() {
  if (!job.value || disposed) return
  try {
    job.value = await api<ExportJob>(`/exports/${job.value.id}`)
    exportError.value = ''
    if (inProgress.value && exportDialog.value?.open) timer = setTimeout(poll, 1500)
  } catch (cause) { exportError.value = message(cause) }
}
async function openExport() {
  if (dirty.value) { error.value = '请先保存修改，再导出当前修订。'; return }
  exportError.value = ''; await nextTick(); exportDialog.value?.showModal()
  if (inProgress.value) poll()
}
async function openPresentation() {
  canvasEditor.value?.finishText(); await nextTick()
  if (dirty.value) { error.value = '请先保存修改，再开始课堂演示。'; return }
  if (doc.value) await router.push(`/decks/${doc.value.docId}/present?page=${pageIndex.value+1}`)
}
async function startExport() {
  if (!doc.value || exportBusy.value) return
  exportBusy.value = true; exportError.value = ''
  try {
    job.value = await post<ExportJob>(`/decks/${doc.value.docId}/exports`, { revision: doc.value.revision, idempotencyKey: exportKey, acceptLossy: acceptLossy.value })
    exportKey = crypto.randomUUID(); exporting.value = true; poll()
  } catch (cause) { exportError.value = message(cause) }
  finally { exportBusy.value = false }
}
async function cancelExport() { if (!job.value) return; try { job.value = await post(`/exports/${job.value.id}/cancel`, {}); stopPolling() } catch (cause) { exportError.value = message(cause) } }
function beforeUnload(event: BeforeUnloadEvent) { if (dirty.value) { event.preventDefault(); event.returnValue = '' } }
function shortcut(event: KeyboardEvent) {
  if (!(event.ctrlKey || event.metaKey)) return
  if (event.key.toLowerCase() === 's') { event.preventDefault(); save() }
  if (event.key.toLowerCase() === 'z' && !(event.target instanceof HTMLElement && (event.target.matches('input,textarea') || event.target.isContentEditable))) { event.preventDefault(); event.shiftKey ? redo() : undo() }
}
function panelKey(event: KeyboardEvent) {
  if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return
  event.preventDefault(); panel.value = event.key === 'Home' ? 'content' : event.key === 'End' ? 'history' : panel.value === 'content' ? 'history' : 'content'
  nextTick(() => document.getElementById(`${panel.value}-tab`)?.focus())
  if (panel.value === 'history') loadHistory().catch(cause => error.value = message(cause))
}
onBeforeRouteLeave(() => mayDiscard())
onMounted(() => { load(); window.addEventListener('beforeunload', beforeUnload); window.addEventListener('keydown', shortcut) })
onBeforeUnmount(() => { disposed = true; stopPolling(); window.removeEventListener('beforeunload', beforeUnload); window.removeEventListener('keydown', shortcut) })
</script>
<template>
  <div v-if="loading" class="loading-state full-height" role="status"><span class="spinner"></span>正在打开课件…</div>
  <main v-else-if="!doc || !catalog" id="main" class="empty-state"><h1>暂时无法打开课件</h1><p role="alert">{{ error }}</p><button class="primary" @click="load">重试</button><RouterLink to="/">返回我的课件</RouterLink></main>
  <div v-else class="editor-shell">
    <header class="editor-header"><RouterLink to="/" class="back-link" aria-label="返回我的课件"><ChevronLeft :size="20" /><span>我的课件</span></RouterLink><span class="header-divider"></span><div class="editor-title"><h1>{{ doc.title }}</h1><span>{{ doc.spec.subject }} / {{ doc.spec.grade }}<span class="revision-tag">修订 {{ doc.revision }}</span></span></div><span class="save-status" role="status"><span v-if="saving" class="spinner"></span><Check v-else-if="!dirty" :size="15" aria-hidden="true" />{{ saving ? '保存中' : dirty ? '有未保存修改' : '已保存' }}</span><button class="secondary compact" :disabled="saving || !dirty" @click="save"><Save :size="16" aria-hidden="true" /><span>保存</span></button><button class="secondary compact" :disabled="saving || dirty" @click="openPresentation">课堂演示</button><button class="primary compact" :disabled="saving || dirty" @click="openExport"><Download :size="16" aria-hidden="true" /><span>导出 PPTX</span></button></header>
    <div v-if="error" class="error-banner editor-error" role="alert">{{ error }}<button class="text-button" @click="mayDiscard() && load()"><RefreshCw :size="15" aria-hidden="true" />重新载入</button></div>
    <div class="editor-body"><aside class="page-rail"><div class="rail-heading"><strong>页面</strong><span>{{ doc.pages.length }} 页</span></div><nav aria-label="课件页面"><button v-for="(page,index) in doc.pages" :key="page.id" class="page-thumb" :class="{ selected: index === pageIndex }" :aria-label="`第 ${index+1} 页：${page.title}`" :aria-current="index === pageIndex ? 'page' : undefined" @click="switchPage(index)"><span class="thumb-number">{{ String(index+1).padStart(2,'0') }}</span><span class="thumb-body"><SlideView :doc="doc" :page="page" :catalog="catalog" thumbnail /><span class="thumb-title">{{ page.title }}</span></span></button></nav></aside>
      <main id="main" tabindex="-1" class="canvas-area"><div class="canvas-toolbar"><span>第 {{ pageIndex+1 }} 页 / 共 {{ doc.pages.length }} 页</span><label class="theme-picker">主题<select aria-label="课件主题" :value="doc.spec.themeRef.id" :disabled="saving" @change="changeTheme"><option v-for="(theme,id) in catalog.themes" :key="id" :value="id">{{ theme.name }}</option></select></label></div><div class="draft-strip"><span class="status-dot"></span><span>{{ isGenerated ? 'AI 生成教学草稿' : '自编教学样本' }}</span><span>教材未指定，待教学审定</span></div><div class="object-toolbar" aria-label="画布工具">
  <button class="secondary compact" :disabled="saving || !(localUndo.length || savedUndo.length)" @click="undo">撤销</button>
  <button class="secondary compact" :disabled="saving || !(localRedo.length || savedRedo.length)" @click="redo">重做</button>
  <button class="secondary compact" :disabled="saving" @click="addText">添加文字</button>
  <button v-if="currentPage && hasReveal(currentPage)" class="secondary compact" :aria-pressed="revealed" @click="revealed=!revealed">{{ revealed ? '返回问题' : '预览答案' }}</button><span class="muted small">单击选择 · 双击改字 · 方向键微调</span>
</div>
<div v-if="previewDoc" class="canvas-sheet"><EditableSlide ref="canvasEditor" :doc="previewDoc" :page="previewDoc.pages[pageIndex]!" :catalog="catalog" :disabled="saving" :selected-id="selectedId" :revealed="revealed" @select="selectedId=$event" @frame="setFrame" @text="editText" @editing="editing=$event" @measured="diagnostics=$event" @failed="renderError=$event" /></div><div v-if="renderError || diagnostics.length" class="layout-issues" role="alert"><AlertTriangle :size="17" aria-hidden="true" /><div><strong>{{ renderError || '当前页面需要调整' }}</strong><p v-for="issue in diagnostics" :key="issue.elementId + issue.code">{{ issue.message }}</p></div></div><div v-else class="canvas-caption"><Check :size="14" aria-hidden="true" /><span>当前页排版检查通过</span><span>教学内容与办公软件兼容性仍需核验</span></div><div class="page-controls"><button class="icon-button" aria-label="上一页" :disabled="pageIndex===0" @click="switchPage(pageIndex-1)"><ChevronLeft :size="19" /></button><span>{{ pageIndex+1 }} / {{ doc.pages.length }}</span><button class="icon-button" aria-label="下一页" :disabled="pageIndex===doc.pages.length-1" @click="switchPage(pageIndex+1)"><ChevronRight :size="19" /></button></div><div v-if="!currentPage?.classroom" class="teacher-notes"><FileText :size="18" aria-hidden="true" /><div><strong>教师备注</strong><p>{{ currentPage?.notes || '暂无备注，可在内容面板中补充。' }}</p><details v-if="pageCitations.length" class="source-evidence"><summary>查看本页资料引用（待核对）</summary><div v-for="citation in pageCitations" :key="citation.id"><strong>{{ doc.evidence.find(item => item.id === citation.evidenceId)?.title }}</strong><p>{{ citation.quote }}</p></div></details></div></div></main>
      <aside class="inspector"><div class="inspector-tabs" @keydown="panelKey" role="tablist" aria-label="编辑面板"><button id="content-tab" role="tab" :tabindex="panel==='content' ? 0 : -1" :aria-selected="panel==='content'" aria-controls="content-panel" @click="panel='content'"><FileText :size="16" aria-hidden="true" />内容</button><button id="history-tab" role="tab" :tabindex="panel==='history' ? 0 : -1" :aria-selected="panel==='history'" aria-controls="history-panel" @click="panel='history'; loadHistory().catch(e=>error=message(e))"><History :size="16" aria-hidden="true" />修改记录</button></div>
        <form v-if="panel==='content'" id="content-panel" role="tabpanel" aria-labelledby="content-tab" class="inspector-form" @submit.prevent="save"><div class="panel-intro"><h2>编辑当前页</h2><p>修改后保存，预览与导出同步更新。</p></div><section class="object-inspector" aria-label="对象属性">
  <label for="object-select">选中对象</label>
  <select id="object-select" v-model="selectedId" :disabled="saving"><option value="">请选择画布对象</option><option v-for="element in currentPage?.elements" :key="element.id" :value="element.id">{{ element.type === 'text' ? (element.blocks.map(b => b.runs.map(r => r.text).join('')).join(' ').slice(0,24) || '空文本框') : element.type === 'image' ? element.alt : element.role }}</option></select>
  <template v-if="selectedElement && selectedSlot">
    <div class="object-grid"><label v-for="(label,key) in {x:'横向位置',y:'纵向位置',w:'宽度',h:'高度'}" :key="key">{{ label }}<input type="number" :aria-label="label" :value="Math.round(selectedSlot.frame[key])" min="0" :max="key==='y'||key==='h' ? 720 : 1280" :disabled="saving || selectedElement.locked" @change="changeFrame(key,$event)"></label></div>
    <label v-if="selectedElement.type === 'text'">文字大小（pt）<input aria-label="文字大小" type="number" :min="selectedElement.role==='title' ? 28 : selectedElement.role==='caption' ? 18 : 20" max="72" :value="selectedSlot.fontSizePt" :disabled="saving || selectedElement.locked" @change="stage({op:'setVisualOverride',elementId:selectedElement.id,visual:{...selectedElement.visualOverride,fontSizePt:Number(($event.target as HTMLInputElement).value)}})"></label>
    <div v-if="selectedElement.type==='text'" class="object-buttons"><button v-for="(label,align) in {left:'左对齐',center:'居中',right:'右对齐'}" :key="align" type="button" class="secondary compact" :disabled="saving||selectedElement.locked" @click="stage({op:'setVisualOverride',elementId:selectedElement.id,visual:{...selectedElement.visualOverride,align}})">{{ label }}</button></div>
    <div class="object-buttons"><button type="button" class="secondary compact" :disabled="saving||selectedElement.locked" @click="changeLayer(-1)">下移一层</button><button type="button" class="secondary compact" :disabled="saving||selectedElement.locked" @click="changeLayer(1)">上移一层</button><button type="button" class="secondary compact" :disabled="saving" @click="stage({op:'setElementProtection',elementId:selectedElement.id,locked:!selectedElement.locked})">{{ selectedElement.locked ? '解锁对象' : '锁定对象' }}</button></div>
    <div class="object-buttons"><button type="button" class="text-button" :disabled="saving||selectedElement.locked||!selectedElement.slotId" @click="stage({op:'setFrameOverride',elementId:selectedElement.id,frame:null})">恢复模板位置</button><button v-if="selectedElement.role!=='title'" type="button" class="text-button" :disabled="saving||selectedElement.locked" @click="stage({op:'deleteElement',elementId:selectedElement.id});selectedId=''">删除对象</button></div>
    <details v-if="selectedElement.type==='image'" class="crop-controls"><summary>图片裁剪（原图百分比）</summary><p class="muted small">先缩小宽高，再调整起点；图片保持比例显示。</p><div class="object-grid"><label v-for="(label,key) in {x:'裁剪起点 X',y:'裁剪起点 Y',w:'裁剪宽度',h:'裁剪高度'}" :key="key">{{ label }}<input :aria-label="label" type="number" min="0" max="100" :value="Math.round((selectedElement.crop?.[key] ?? (key==='w'||key==='h' ? 1 : 0))*100)" :disabled="saving||selectedElement.locked" @change="changeCrop(key,$event)"></label></div><button class="text-button" type="button" :disabled="saving||selectedElement.locked" @click="stage({op:'setImageCrop',elementId:selectedElement.id,crop:null})">恢复完整图片</button></details>
  </template>
  <label for="image-library">课堂配图</label><select id="image-library" v-model="imageChoice" :disabled="saving||uploading||!library.length"><option v-if="!library.length" value="" disabled>暂无上传图片</option><option v-for="item in library" :key="item.asset.id" :value="item.asset.id">{{ item.label }}</option></select>
  <p v-if="!library.length" class="field-help" role="status">请先上传需要使用的图片，再插入或替换课件配图。</p>
  <img v-if="imageChoice" class="asset-preview" :src="`/api/assets/${imageChoice}`" alt="选中的课堂素材预览">
  <div class="object-buttons"><button type="button" class="secondary compact" :disabled="saving||uploading||!imageChoice" @click="useImage()">插入图片</button><button v-if="selectedElement?.type==='image'" type="button" class="secondary compact" :disabled="saving||uploading||selectedElement.locked||!imageChoice" @click="useImage(true)">替换图片</button></div>
  <label for="image-upload">{{ uploading ? '正在上传…' : '上传自己的图片' }}</label><input id="image-upload" type="file" accept="image/png,image/jpeg,image/webp" :disabled="saving||uploading" @change="uploadImage"><p class="muted small">支持 PNG、JPEG、WebP，最多 10 MB。</p>
</section>
<label for="deck-title">课件名称</label><input id="deck-title" v-model="titleDraft" @focus="checkpoint" maxlength="160" required :disabled="saving"><template v-for="element in textElements" :key="element.id"><label :for="`text-${element.id}`">{{ element.role==='title' ? '页面标题' : element.role==='subtitle' ? '副标题' : element.role==='caption' ? '图表说明' : '正文' }}</label><textarea :id="`text-${element.id}`" v-model="textDraft[element.id]" @focus="checkpoint" :rows="element.role==='title' ? 2 : 6" maxlength="12000" :disabled="saving || element.locked" spellcheck="false"></textarea></template><div v-if="currentPage?.elements.some(e=>e.type==='formula')" class="inline-note">本页公式保留 LaTeX，当前按图片导出。</div><div v-if="currentPage?.elements.some(e=>e.type==='table')" class="inline-note">表格以原生对象导出，可在 PowerPoint 中编辑单元格。</div><label v-if="!currentPage?.classroom" for="page-notes">教师备注</label><textarea v-if="!currentPage?.classroom" id="page-notes" v-model="notesDraft" @focus="checkpoint" rows="5" maxlength="12000" :disabled="saving"></textarea><div class="panel-actions"><button class="primary full" :disabled="saving || !dirty"><Save :size="16" aria-hidden="true" />{{ saving ? '正在保存…' : '保存修改' }}</button><button v-if="dirty" type="button" class="text-button" @click="resetDraft">放弃未保存修改</button><span class="muted small" role="status">{{ notice || '支持 Ctrl / ⌘ + S 保存' }}</span></div></form>
        <section v-else id="history-panel" role="tabpanel" aria-labelledby="history-tab" class="history-panel"><div class="panel-intro"><h2>每次修改，都有记录</h2><p>恢复历史内容会创建新修订。</p></div><ol><li v-for="entry in history" :key="entry.revision"><div><strong>修订 {{ entry.revision }}</strong><span v-if="entry.revision===doc.revision" class="current-tag">当前</span></div><p>{{ entry.reason }}</p><time>{{ new Date(entry.createdAt).toLocaleString('zh-CN') }}</time><button v-if="entry.revision!==doc.revision" class="text-button" :disabled="saving" @click="restore(entry.revision)">恢复此修订</button></li></ol></section>
      </aside>
    </div>
    <dialog ref="exportDialog" class="export-dialog" aria-labelledby="export-title" @close="stopPolling"><header><div><p class="quiet-label">文件交付</p><h2 id="export-title">导出 PPTX</h2></div><button class="icon-button" aria-label="关闭导出窗口" @click="exportDialog?.close()"><X :size="20" /></button></header><p>{{ doc.title }}</p><div class="export-spec"><span>固定修订 {{ doc.revision }}</span><span>{{ doc.pages.length }} 个课堂页面<span v-if="presentationCount!==doc.pages.length"> · 分步导出 {{ presentationCount }} 页</span></span><span>16:9</span></div><ul class="export-notes"><li v-if="presentationCount!==doc.pages.length">按“问题页 → 揭示页”导出，答案不会提前出现在问题页。</li><li>文字、表格以原生对象导出。</li><li>公式以图片导出，图像内容无法直接修改。</li><li>目标设备需安装 Noto Sans SC 字体。</li><li>文件作为草稿交付，尚未通过教学审定与目标办公软件核验。</li></ul><label class="checkbox-label"><input v-model="acceptLossy" type="checkbox">我接受公式按图片导出，并将核验最终课件。</label><p v-if="exportError" role="alert" class="error-message">{{ exportError }}</p><section v-if="job" class="export-progress" aria-live="polite"><strong>{{ job.status==='queued' ? '等待导出' : job.status==='running' ? '正在排版与生成文件' : job.status==='succeeded' ? '文件已准备好' : job.status==='cancelled' ? '导出已取消' : '导出未完成' }}</strong><p>对应修订 {{ job.revision }}<span v-if="job.revision!==doc.revision">，与当前修订不同</span></p><p v-if="job.status==='queued'" class="muted small">排队较久时，请管理员检查导出 Worker。</p><p v-if="job.status==='failed'" class="error-message">{{ job.errorCode==='layout_invalid' ? '排版检查发现溢出，请调整内容后重新导出。' : '请检查排版、字体和浏览器依赖后重试。' }}</p><a v-if="job.status==='succeeded'" class="primary full" :href="`/api/exports/${job.id}/download`"><Download :size="17" aria-hidden="true" />下载 PPTX（修订 {{ job.revision }}）</a><button v-if="inProgress" class="secondary" @click="cancelExport">取消导出</button><button v-if="exportError" class="text-button" @click="poll">重新查询任务</button><details v-if="job.report"><summary>查看导出报告</summary><pre>{{ JSON.stringify(job.report,null,2) }}</pre></details></section><button v-if="!inProgress" class="primary full" :disabled="!acceptLossy || exportBusy" @click="startExport">{{ exportBusy ? '正在提交…' : '导出当前修订' }}</button></dialog>
  </div>
</template>
