import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError, api, message, post } from '../api/client'
import type { components } from '../api/generated'
import type { NativeDeck, WebOperation, WebPresentation } from '../api/native'

type Job = components['schemas']['GenerationView']
type Asset = {url:string;width:number;height:number}
export function useWebDeck() {
  const route=useRoute(),router=useRouter()
  const view=ref<WebPresentation>(),loading=ref(true),saving=ref(false),error=ref(''),notice=ref('')
  const history=ref<{revision:number;reason:string;createdAt:string}[]>([]),historyError=ref('')
  const sourceJob=ref<Job>(),outlineError=ref(''),currentRevision=ref(0),pageIndex=ref(0),selectedId=ref('')
  const operations=ref<WebOperation[]>([]),undoStack=ref<WebOperation[][]>([]),redoStack=ref<WebOperation[][]>([]),activeText=ref(false)
  const assets=ref<Record<string,Asset>>({}),uploading=ref(false),regenerating=ref(false)
  const id=computed(()=>String(route.params.id)),deck=computed(()=>view.value?.deck)
  const dirty=computed(()=>activeText.value || operations.value.length>0)
  const editable=computed(()=>!!deck.value && deck.value.revision===currentRevision.value)
  const downloadUrl=computed(()=>deck.value?`/api/native/decks/${deck.value.docId}/revisions/${deck.value.revision}/file`:'')
  let disposed=false,serial=0,saveKey=crypto.randomUUID(),regenKey=crypto.randomUUID(),regenSource=''
  let restoreKey=crypto.randomUUID(),restoreTarget=0
  const pages=computed(()=>{
    const result=(view.value?.pages??[]).map(page=>({...page,objects:page.objects.map(obj=>({...obj,frame:{...obj.frame},crop:obj.crop?{...obj.crop}:undefined}))}))
    for(const operation of operations.value){
      const page=result.find(p=>p.id===operation.pageId);if(!page)continue
      if(operation.op==='insert'){
        const image=operation.assetId?assets.value[operation.assetId]:undefined
        page.objects.push({id:operation.objectId,name:operation.kind==='text'?'新增文字':'新增图片',kind:operation.kind,frame:{...operation.frame},text:operation.text??'',style:{fontSize:'32px',lineHeight:'40px',color:'#243746',fontFamily:'sans-serif',padding:'0px',justifyContent:'flex-start',textAlign:'left'},canEditText:operation.kind==='text',canTransform:true,canDelete:true,entranceStep:null,imageUrl:image?.url??'',imageWidth:image?.width??1,imageHeight:image?.height??1,crop:{x:0,y:0,w:1,h:1},limitation:''})
        continue
      }
      const object=page.objects.find(obj=>obj.id===operation.objectId);if(!object)continue
      if(operation.op==='text')object.text=operation.text
      if(operation.op==='frame')object.frame={...operation.frame}
      if(operation.op==='crop')object.crop={...operation.crop}
      if(operation.op==='delete')page.objects=page.objects.filter(obj=>obj.id!==operation.objectId)
      if(operation.op==='image'){
        const image=assets.value[operation.assetId]
        if(image){object.imageUrl=image.url;object.imageWidth=image.width;object.imageHeight=image.height;object.crop={x:0,y:0,w:1,h:1}}
      }
    }
    return result
  })
  const page=computed(()=>pages.value[pageIndex.value]),selected=computed(()=>page.value?.objects.find(obj=>obj.id===selectedId.value))
  function stage(operation:WebOperation){
    if(saving.value || loading.value || !editable.value)return
    if(operations.value.length>=200){error.value='本次编辑操作较多，请先保存再继续。';return}
    undoStack.value.push(structuredClone(operations.value.map(op=>JSON.parse(JSON.stringify(op)))))
    if(undoStack.value.length>100)undoStack.value.shift()
    redoStack.value=[];operations.value=[...operations.value,operation];saveKey=crypto.randomUUID();error.value=''
  }
  function discard(){operations.value=[];undoStack.value=[];redoStack.value=[];selectedId.value='';activeText.value=false;saveKey=crypto.randomUUID()}
  function undo(){if(saving.value || loading.value || uploading.value)return;const previous=undoStack.value.pop();if(previous){redoStack.value.push(operations.value);operations.value=previous;saveKey=crypto.randomUUID()}}
  function redo(){if(saving.value || loading.value || uploading.value)return;const previous=redoStack.value.pop();if(previous){undoStack.value.push(operations.value);operations.value=previous;saveKey=crypto.randomUUID()}}
  async function load(revision?:number){
    const token=++serial,deckId=id.value;loading.value=true;error.value=''
    const responses=await Promise.allSettled([api<WebPresentation>(`/native/decks/${deckId}/web${revision?`?revision=${revision}`:''}`),api<NativeDeck>(`/decks/${deckId}`),api<typeof history.value>(`/decks/${deckId}/history`),api<Job>(`/decks/${deckId}/generation`)] as const)
    if(disposed || token!==serial)return
    const [presentation,current,revisions,job]=responses
    if(presentation.status==='fulfilled'){
      view.value=presentation.value;currentRevision.value=current.status==='fulfilled'?current.value.revision:0
      pageIndex.value=Math.max(0,Math.min(pageIndex.value,presentation.value.pages.length-1));discard()
      if(current.status==='rejected')error.value='当前修订状态读取失败，保存前请重新载入。'
    }else{currentRevision.value=0;error.value=message(presentation.reason)}
    if(revisions.status==='fulfilled'){history.value=revisions.value;historyError.value=''}else historyError.value=message(revisions.reason)
    if(job.status==='fulfilled'){sourceJob.value=job.value;outlineError.value=''}else{sourceJob.value=undefined;outlineError.value=job.reason instanceof ApiError && job.reason.code==='outline_missing'?'本课件没有可复用的已确认大纲。':message(job.reason)}
    loading.value=false
  }
  async function save(){
    if(!deck.value || !operations.value.length || saving.value || uploading.value || loading.value || !editable.value)return false
    saving.value=true;error.value=''
    try{
      const saved=await post<NativeDeck>(`/native/decks/${id.value}/web`,{baseRevision:deck.value.revision,idempotencyKey:saveKey,operations:operations.value})
      discard();notice.value=`已保存修订 ${saved.revision}，下载文件已同步更新。`
      await load();return true
    }catch(cause){error.value=message(cause);return false}
    finally{saving.value=false}
  }
  async function registerImage(assetId:string){
    const url=`/api/assets/${encodeURIComponent(assetId)}`,image=new Image();image.src=url;await image.decode()
    assets.value={...assets.value,[assetId]:{url,width:image.naturalWidth,height:image.naturalHeight}}
  }
  async function upload(file:File,replace=false){
    if(!page.value || uploading.value)return
    uploading.value=true;error.value=''
    try{
      const form=new FormData();form.append('file',file)
      const result=await api<components['schemas']['ImageAssetView']>('/images',{method:'POST',body:form})
      await registerImage(result.asset.id)
      if(replace && selected.value?.kind==='image')stage({op:'image',pageId:page.value.id,objectId:selected.value.id,assetId:result.asset.id})
      else{const objectId='web_'+crypto.randomUUID().replaceAll('-','');stage({op:'insert',pageId:page.value.id,objectId,kind:'image',text:'',frame:{x:25,y:25,w:45,h:45},assetId:result.asset.id});selectedId.value=objectId}
    }catch(cause){error.value=message(cause)}finally{uploading.value=false}
  }
  async function restore(revision:number){
    if(!deck.value || saving.value || dirty.value)return
    if(!window.confirm(`将修订 ${revision} 恢复为新的当前修订？现有历史会保留。`))return
    if(restoreTarget!==revision){restoreTarget=revision;restoreKey=crypto.randomUUID()}
    saving.value=true;error.value=''
    try{await post(`/native/decks/${id.value}/restore`,{baseRevision:currentRevision.value,revision,idempotencyKey:restoreKey});restoreKey=crypto.randomUUID();await load();notice.value='已恢复为新的当前修订。'}
    catch(cause){error.value=message(cause)}finally{saving.value=false}
  }
  async function regenerate(){
    if(!sourceJob.value?.planHash || regenerating.value || dirty.value)return
    if(!window.confirm('按当前已确认大纲创建新课件，保留原课件及所有网页编辑。网页人工修改不会反向改写大纲。是否继续？'))return
    const signature=`${sourceJob.value.id}:${sourceJob.value.planHash}`
    if(signature!==regenSource){regenSource=signature;regenKey=crypto.randomUUID()}
    regenerating.value=true;error.value=''
    try{const created=await post<Job>(`/generations/${sourceJob.value.id}/regenerate`,{planHash:sourceJob.value.planHash,idempotencyKey:regenKey});regenKey=crypto.randomUUID();regenerating.value=false;await router.push({path:'/generate',query:{job:created.id}})}
    catch(cause){error.value=message(cause)}finally{regenerating.value=false}
  }
  watch(id,()=>{serial++;view.value=undefined;sourceJob.value=undefined;discard();const requested=Number(route.query.page??1);pageIndex.value=Number.isInteger(requested)&&requested>0?requested-1:0;const revision=Number(route.query.revision);void load(Number.isInteger(revision)&&revision>0?revision:undefined)},{immediate:true})
  onBeforeUnmount(()=>{disposed=true;serial++})
  return {view,deck,pages,page,selected,selectedId,pageIndex,loading,saving,error,notice,history,historyError,outlineError,sourceJob,currentRevision,dirty,editable,activeText,operations,undoStack,redoStack,uploading,regenerating,downloadUrl,stage,discard,undo,redo,load,save,upload,restore,regenerate}
}
