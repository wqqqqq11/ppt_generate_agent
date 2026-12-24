<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, RouterLink, useRouter } from 'vue-router'
import { Check, ChevronLeft, ChevronRight, Download, FileText, History, Save } from '@lucide/vue'
import NativeCanvas from '../components/NativeCanvas.vue'
import NativeSlidePreview from '../components/NativeSlidePreview.vue'
import { useWebDeck } from '../composables/useWebDeck'
import type { WebFrame } from '../api/native'
const router=useRouter()
const {view,deck,pages,page,selected,selectedId,pageIndex,loading,saving,error,notice,history,historyError,outlineError,sourceJob,currentRevision,dirty,editable,activeText,undoStack,redoStack,uploading,regenerating,downloadUrl,stage,discard,undo,redo,load,save,upload,restore,regenerate}=useWebDeck()
const panel=ref<'content'|'history'>('content'),preview=ref(false),canvasEpoch=ref(0),canvas=ref<InstanceType<typeof NativeCanvas>>(),fileInput=ref<HTMLInputElement>()
let replacing=false
const blocked=computed(()=>saving.value || uploading.value || regenerating.value)
const frameLabels:{key:keyof WebFrame;label:string}[]=[{key:'x',label:'横向位置 %'},{key:'y',label:'纵向位置 %'},{key:'w',label:'宽度 %'},{key:'h',label:'高度 %'}]
const cropLabels:{key:'x'|'y'|'w'|'h';label:string}[]=[{key:'x',label:'裁剪起点 X %'},{key:'y',label:'裁剪起点 Y %'},{key:'w',label:'裁剪宽度 %'},{key:'h',label:'裁剪高度 %'}]
const previewUrl=(index:number)=>deck.value?`/api/native/decks/${deck.value.docId}/revisions/${deck.value.revision}/preview/${index+1}`:''
function frameChanged(objectId:string,frame:WebFrame){if(page.value)stage({op:'frame',pageId:page.value.id,objectId,frame})}
function textChanged(objectId:string,text:string){if(page.value)stage({op:'text',pageId:page.value.id,objectId,text})}
function inspectorText(event:Event){const object=selected.value;if(object)textChanged(object.id,(event.target as HTMLTextAreaElement).value)}
function frameInput(key:keyof WebFrame,event:Event){if(!selected.value)return;const value=Number((event.target as HTMLInputElement).value),frame={...selected.value.frame,[key]:value};if(!Number.isFinite(value)||frame.x<0||frame.y<0||frame.w<=0||frame.h<=0||frame.x+frame.w>100.001||frame.y+frame.h>100.001){error.value='对象位置和尺寸必须位于页面范围内。';return};frameChanged(selected.value.id,frame)}
function cropInput(key:'x'|'y'|'w'|'h',event:Event){if(!selected.value || !page.value)return;const previous=selected.value.crop,crop={x:previous?.x??0,y:previous?.y??0,w:previous?.w??1,h:previous?.h??1,[key]:Number((event.target as HTMLInputElement).value)/100};if(!Object.values(crop).every(Number.isFinite)||crop.x<0||crop.y<0||crop.w<.01||crop.h<.01||crop.x+crop.w>1.000001||crop.y+crop.h>1.000001){error.value='裁剪起点与宽高必须位于原图范围内。';return};stage({op:'crop',pageId:page.value.id,objectId:selected.value.id,crop})}
function discardChanges(){canvas.value?.finishText(true);discard();canvasEpoch.value++}
async function undoCurrent(){canvas.value?.finishText();await nextTick();undo();canvasEpoch.value++}
async function redoCurrent(){canvas.value?.finishText();await nextTick();redo();canvasEpoch.value++}
async function saveCurrent(){canvas.value?.finishText();await nextTick();await save()}
function mayDiscard(){canvas.value?.finishText();return !dirty.value || window.confirm('有未保存的网页修改。放弃这些修改并继续？')}
function switchPage(index:number){if(blocked.value)return;canvas.value?.finishText();pageIndex.value=index;selectedId.value=''}
function addText(){if(!page.value)return;const objectId='web_'+crypto.randomUUID().replaceAll('-','');stage({op:'insert',pageId:page.value.id,objectId,kind:'text',text:'双击输入文字',frame:{x:15,y:25,w:40,h:18}});selectedId.value=objectId;preview.value=false}
function deleteObject(){if(page.value && selected.value?.canDelete){stage({op:'delete',pageId:page.value.id,objectId:selected.value.id});selectedId.value=''}}
function chooseImage(replace=false){replacing=replace;fileInput.value?.click()}
async function imageChosen(event:Event){const input=event.target as HTMLInputElement,file=input.files?.[0];if(file)await upload(file,replacing);input.value='';preview.value=false}
async function present(){canvas.value?.finishText();await nextTick();if(dirty.value){error.value='请先保存修改，再开始浏览器播放。';return};if(deck.value)await router.push({path:`/decks/${deck.value.docId}/present`,query:{page:pageIndex.value+1,revision:deck.value.revision}})}
async function showRevision(revision:number){if(blocked.value || !mayDiscard())return;await load(revision);preview.value=true}
async function refresh(){if(!blocked.value && mayDiscard()){await load();canvasEpoch.value++}}
function panelKey(event:KeyboardEvent){if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;event.preventDefault();panel.value=event.key==='Home'?'content':event.key==='End'?'history':panel.value==='content'?'history':'content';void nextTick(()=>document.getElementById(`web-${panel.value}-tab`)?.focus())}
function beforeUnload(event:BeforeUnloadEvent){if(dirty.value){event.preventDefault();event.returnValue=''}}
function shortcut(event:KeyboardEvent){if(!(event.ctrlKey||event.metaKey))return;if(event.key.toLowerCase()==='s'){event.preventDefault();void saveCurrent()}if(event.key.toLowerCase()==='z' && !(event.target instanceof HTMLElement && (event.target.closest('input,textarea') || event.target.isContentEditable))){event.preventDefault();void(event.shiftKey?redoCurrent():undoCurrent())}}
onBeforeRouteLeave(()=>!blocked.value && mayDiscard())
onBeforeRouteUpdate((to,from)=>to.params.id===from.params.id || !blocked.value && mayDiscard())
onMounted(()=>{window.addEventListener('beforeunload',beforeUnload);window.addEventListener('keydown',shortcut)})
onBeforeUnmount(()=>{window.removeEventListener('beforeunload',beforeUnload);window.removeEventListener('keydown',shortcut)})
</script>
<template>
  <div v-if="loading && !deck" class="loading-state full-height" role="status"><span class="spinner"/>正在准备网页工作台…</div>
  <main v-else-if="!deck || !view" id="main" class="empty-state"><h1>暂时无法打开课件</h1><p role="alert">{{ error }}</p><button class="primary" @click="load()">重新载入</button><RouterLink to="/">我的课件</RouterLink></main>
  <div v-else class="editor-shell native-editor-workbench">
    <header class="editor-header"><RouterLink to="/" class="back-link" aria-label="返回我的课件"><ChevronLeft :size="20"/><span>我的课件</span></RouterLink><span class="header-divider"/><div class="editor-title"><h1>{{ deck.title }}</h1><span>{{ deck.subject }} / {{ deck.grade }}<span class="revision-tag">修订 {{ deck.revision }}</span></span></div><span class="save-status" role="status"><span v-if="saving" class="spinner"/><Check v-else-if="!dirty" :size="15"/>{{ saving?'保存中':dirty?'有未保存修改':editable?'已保存':'历史修订' }}</span><button class="secondary compact" :disabled="blocked || loading || !dirty || !editable" @click="saveCurrent"><Save :size="16"/>保存</button><button class="secondary compact" :disabled="blocked || dirty || loading" @click="present">课堂演示</button><a v-if="!dirty && !blocked" class="primary compact" :href="downloadUrl"><Download :size="16"/>下载 PPTX</a><button v-else class="primary compact" disabled>保存后下载</button></header>
    <div v-if="error" class="error-banner editor-error" role="alert">{{ error }}<button class="text-button" :disabled="blocked" @click="refresh">重新载入</button></div><p v-if="notice" class="native-workbench-notice" role="status">{{ notice }}</p><p v-if="loading" class="native-workbench-notice" role="status">正在读取修订画布和修改记录…</p>
    <div class="editor-body">
      <aside class="page-rail"><div class="rail-heading"><strong>页面</strong><span>{{ pages.length }} 页</span></div><nav aria-label="课件页面"><button v-for="(item,index) in pages" :key="item.id" class="page-thumb" :class="{selected:index===pageIndex}" :disabled="blocked || loading" :aria-current="index===pageIndex?'page':undefined" :aria-label="`第 ${index+1} 页：${item.title}`" @click="switchPage(index)"><span class="thumb-number">{{ String(index+1).padStart(2,'0') }}</span><span class="thumb-body"><NativeSlidePreview :src="previewUrl(index)" :aspect="view.aspect" :title="`已保存修订第 ${index+1} 页`" thumbnail/><span class="thumb-title">{{ item.title }}</span></span></button></nav></aside>
      <main id="main" tabindex="-1" class="canvas-area">
        <div class="canvas-toolbar"><span>第 {{ pageIndex+1 }} 页 / 共 {{ pages.length }} 页</span><span class="template-label">模板：{{ deck.templateName }}</span></div>
        <div class="object-toolbar" aria-label="画布工具"><button class="secondary compact" :disabled="blocked || loading || !undoStack.length" @click="undoCurrent">撤销</button><button class="secondary compact" :disabled="blocked || loading || !redoStack.length" @click="redoCurrent">重做</button><button class="secondary compact" :disabled="blocked || loading || !editable" @click="addText">添加文字</button><button class="secondary compact" :disabled="blocked || loading || !editable" @click="chooseImage()">插入图片</button><button class="secondary compact" :disabled="dirty || blocked" @click="preview=!preview">{{ preview?'返回编辑画布':'查看已保存预览' }}</button></div>
        <input ref="fileInput" type="file" accept="image/png,image/jpeg,image/webp" class="visually-hidden" aria-label="选择图片" @change="imageChosen">
        <div v-if="page" class="canvas-sheet"><NativeSlidePreview v-if="preview" :src="previewUrl(pageIndex)" :aspect="view.aspect" :title="page.title"/><NativeCanvas v-else :key="`${page.id}:${canvasEpoch}`" ref="canvas" :page="page" :aspect="view.aspect" :selected-id="selectedId" :disabled="blocked || loading || !editable" @select="selectedId=$event" @frame="frameChanged" @text="textChanged" @editing="activeText=$event"/></div>
        <p class="canvas-caption">{{ preview?'预览直接来自当前保存的 PPTX。':'双击改字，拖动调整位置，拖动右下角调整尺寸。编辑画布可能存在字体差异，保存后可核对原生预览。' }}</p>
        <div class="page-controls"><button class="icon-button" aria-label="上一页" :disabled="blocked || pageIndex===0" @click="switchPage(pageIndex-1)"><ChevronLeft :size="18"/></button><span>{{ pageIndex+1 }} / {{ pages.length }}</span><button class="icon-button" aria-label="下一页" :disabled="blocked || pageIndex===pages.length-1" @click="switchPage(pageIndex+1)"><ChevronRight :size="18"/></button></div><p v-for="warning in page?.warnings??[]" :key="warning" class="inline-note">{{ warning }}</p>
      </main>
      <aside class="inspector"><div class="inspector-tabs" role="tablist" aria-label="编辑面板" @keydown="panelKey"><button id="web-content-tab" role="tab" aria-controls="web-content-panel" :tabindex="panel==='content'?0:-1" :aria-selected="panel==='content'" @click="panel='content'"><FileText :size="16"/>内容</button><button id="web-history-tab" role="tab" aria-controls="web-history-panel" :tabindex="panel==='history'?0:-1" :aria-selected="panel==='history'" @click="panel='history'"><History :size="16"/>修改记录</button></div>
        <section v-if="panel==='content'" id="web-content-panel" class="inspector-form" role="tabpanel" aria-labelledby="web-content-tab"><div class="panel-intro"><h2>编辑当前页面</h2><p>网页修改保存到原生 PPTX 新修订。</p></div>
          <label for="object-choice">选择对象</label><select id="object-choice" v-model="selectedId" :disabled="blocked"><option value="">请选择画布对象</option><option v-for="object in page?.objects??[]" :key="object.id" :value="object.id">{{ object.name }} · {{ ({text:'文字',image:'图片',audio:'音频',video:'视频'})[object.kind] }}</option></select>
          <template v-if="selected"><h3 class="native-content-heading">{{ selected.name }}</h3><label v-if="selected.kind==='text'" for="native-text">文字内容</label><textarea v-if="selected.kind==='text'" id="native-text" :key="selected.id" :value="selected.text" :disabled="blocked || !editable || !selected.canEditText" rows="7" maxlength="12000" @change="inspectorText"/><p v-if="selected.limitation" class="inline-note">{{ selected.limitation }}</p>
            <div class="object-grid"><label v-for="field in frameLabels" :key="field.key">{{ field.label }}<input type="number" min="0" max="100" step="0.1" :value="Number(selected.frame[field.key].toFixed(2))" :disabled="blocked || !editable || !selected.canTransform" @change="frameInput(field.key,$event)"></label></div>
            <template v-if="selected.kind==='image'"><div class="object-buttons"><button class="secondary compact" :disabled="blocked || !editable" @click="chooseImage(true)">{{ uploading?'正在上传…':'替换图片' }}</button></div><details class="crop-controls"><summary>裁剪图片</summary><div class="object-grid"><label v-for="field in cropLabels" :key="field.key">{{ field.label }}<input type="number" min="0" max="100" step="1" :value="Math.round((selected.crop?.[field.key]??(field.key==='w'||field.key==='h'?1:0))*100)" :disabled="blocked || !editable" @change="cropInput(field.key,$event)"></label></div></details></template>
            <div class="object-buttons"><button class="text-button" :disabled="blocked || !editable || !selected.canDelete" @click="deleteObject">删除对象</button></div><p v-if="!selected.canDelete" class="muted small">此对象带有原生关联或形状外观，当前保留其对象结构。</p>
          </template><p v-else class="inline-note">点击画布中的文字或图片，即可编辑。也可以添加文字和图片。</p>
          <div class="panel-actions"><button class="primary full" :disabled="blocked || loading || !dirty || !editable" @click="saveCurrent"><Save :size="16"/>{{ saving?'正在保存并渲染…':'保存修改' }}</button><button v-if="dirty" class="text-button" :disabled="blocked" @click="discardChanges">放弃未保存修改</button></div>
          <div class="native-regeneration"><h3>按大纲重新生成</h3><p>沿用当前已确认大纲和素材，创建新课件。原课件及人工编辑保留。</p><button class="secondary full" :disabled="blocked || dirty || loading || !sourceJob?.planHash" @click="regenerate">{{ regenerating?'正在创建新任务…':'按当前大纲重新生成' }}</button><p v-if="outlineError" class="muted small">{{ outlineError }}</p></div>
        </section>
        <section v-else id="web-history-panel" class="history-panel" role="tabpanel" aria-labelledby="web-history-tab"><div class="panel-intro"><h2>每次修改，都有记录</h2><p>查看或恢复历史修订，原文件保留。</p></div><p v-if="historyError" class="error-message">{{ historyError }}</p><ol><li v-for="entry in history" :key="entry.revision"><div><strong>修订 {{ entry.revision }}</strong><span v-if="entry.revision===currentRevision" class="current-tag">当前</span></div><p>{{ entry.reason }}</p><time>{{ new Date(entry.createdAt).toLocaleString('zh-CN') }}</time><div class="object-buttons"><button class="text-button" :disabled="blocked" @click="showRevision(entry.revision)">{{ entry.revision===deck.revision?'正在查看':'查看此修订' }}</button><button v-if="entry.revision!==currentRevision" class="text-button" :disabled="blocked || dirty" @click="restore(entry.revision)">恢复此修订</button></div></li></ol></section>
      </aside>
    </div>
  </div>
</template>
<style scoped>
.native-regeneration{margin-top:28px;padding-top:20px;border-top:1px solid var(--line);font-size:12px;line-height:1.8}.native-regeneration h3{font-size:14px}.native-regeneration p{margin:10px 0}.inspector-form select{width:100%;font-size:12px;min-height:40px}.canvas-caption{display:block;line-height:1.8}.object-toolbar{flex-wrap:wrap}
</style>
