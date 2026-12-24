import { computed, onBeforeUnmount, onMounted, reactive, watch } from 'vue'
import type { WebMediaCue, WebObject, WebPage } from '../api/native'

type State = {playing:boolean;waiting:boolean;done:boolean;skipped:boolean;error:string;position:number;duration:number}
type Clock = {id:string;action:WebMediaCue['action'];remaining:number;started:number;timer?:ReturnType<typeof setTimeout>;run:()=>void}

/** One page owns every element, cue clock and pending play promise. */
export function useNativeMedia(page:()=>WebPage, step:()=>number, enabled:()=>boolean, presentation:()=>boolean) {
  const nodes=new Map<string,HTMLMediaElement>(), cleanup=new Map<string,()=>void>(), callbacks=new Map<string,(node:unknown)=>void>()
  const states=reactive<Record<string,State>>({})
  const executed=new Set<string>(), clocks=new Set<Clock>(), resumeOnVisible=new Set<string>()
  const requestedSeek=new Map<string,number>()
  const requests=new Map<string,number>()
  let epoch=0,disposed=false
  const objects=computed(()=>page().objects.filter(object=>object.kind==='audio'||object.kind==='video'))
  function state(id:string) {return states[id]??(states[id]={playing:false,waiting:false,done:false,skipped:false,error:'',position:0,duration:0})}
  function object(id:string){return objects.value.find(item=>item.id===id)}
  function visible(item:WebObject){return !presentation() || item.entranceStep==null || item.entranceStep<=step()}
  function seek(node:HTMLMediaElement,value:number){if(node.readyState>0 && Number.isFinite(node.duration))node.currentTime=Math.min(Math.max(0,value),node.duration)}
  function endAt(item:WebObject,node:HTMLMediaElement){return Math.min(item.playback?.endSeconds??Infinity,node.duration-(item.playback?.endTrimSeconds??0))}
  function cancelClocks(id?:string,action?:WebMediaCue['action']){for(const clock of clocks){if(id && clock.id!==id || action && clock.action!==action)continue;clearTimeout(clock.timer);clocks.delete(clock)}}
  function arm(clock:Clock){
    if(disposed || !enabled() || document.hidden || clock.timer!==undefined)return
    clock.started=performance.now()
    clock.timer=setTimeout(()=>{clocks.delete(clock);clock.timer=undefined;clock.run()},clock.remaining)
  }
  function signalEnd(id:string){
    if(presentation())for(const item of objects.value)for(const [index,cue] of (item.playback?.cues??[]).entries())if(cue.afterObjectId===id)schedule(item,index,cue)
  }
  function finish(id:string){
    const current=state(id);if(current.done)return
    requests.set(id,(requests.get(id)??0)+1)
    nodes.get(id)?.pause();current.playing=false;current.waiting=false;current.done=true
    cancelClocks(id);signalEnd(id)
  }
  async function play(id:string,from?:number|null){
    const item=object(id),node=nodes.get(id)
    if(!item || !node || !enabled() || !visible(item))return
    const current=state(id),token=epoch,request=(requests.get(id)??0)+1
    requests.set(id,request)
    current.error='';current.waiting=true;current.done=false;current.skipped=false
    if(node.readyState>0 && Number.isFinite(node.duration) && endAt(item,node)<=(item.playback?.startSeconds??0)){current.error='原生裁剪窗口超出媒体实际时长，请下载 PPTX 核对或跳过此媒体。';current.waiting=false;return}
    if(node.error)node.load()
    if(from!=null){requestedSeek.set(id,Math.max(from,item.playback?.startSeconds??0));seek(node,requestedSeek.get(id)!)}
    else if(node.ended || node.currentTime>=endAt(item,node))seek(node,item.playback?.startSeconds??0)
    try{
      await node.play()
      if(disposed || !enabled() || nodes.get(id)!==node || !visible(item)){node.pause();return}
      if(token!==epoch || requests.get(id)!==request)return
      current.waiting=false;current.playing=!node.paused
    }catch(error){
      if(disposed || token!==epoch || !enabled() || requests.get(id)!==request)return
      current.waiting=false;current.playing=false
      current.error=error instanceof DOMException && error.name==='NotAllowedError'?'浏览器限制了自动播放，请点击播放。':error instanceof DOMException && error.name==='AbortError'?'播放已中断，可点击继续播放。':'此媒体暂时无法播放，请重试或下载 PPTX。'
    }
  }
  function act(item:WebObject,cue:WebMediaCue){
    if(disposed || !enabled() || !visible(item) || state(item.id).skipped)return
    const node=nodes.get(item.id);if(!node)return
    if(cue.action==='play')void play(item.id,cue.fromSeconds)
    else {cancelClocks(item.id,'play');requests.set(item.id,(requests.get(item.id)??0)+1);node.pause();state(item.id).playing=false;state(item.id).waiting=false;if(cue.action==='stop'){seek(node,item.playback?.startSeconds??0);finish(item.id)}}
  }
  function schedule(item:WebObject,index:number,cue:WebMediaCue,repeat=false){
    if(!nodes.has(item.id))return
    const key=`${item.id}:${index}`
    if(!repeat && executed.has(key) || state(item.id).skipped)return
    executed.add(key)
    if(cue.action==='play'){state(item.id).waiting=true;state(item.id).done=false}
    if(!cue.delayMs){act(item,cue);return}
    const clock:Clock={id:item.id,action:cue.action,remaining:cue.delayMs,started:0,run:()=>act(item,cue)}
    clocks.add(clock);arm(clock)
  }
  function applyStep(){
    if(!enabled() || !presentation() || document.hidden)return
    for(const item of objects.value){
      if(!visible(item)){nodes.get(item.id)?.pause();continue}
      for(const [index,cue] of (item.playback?.cues??[]).entries())if(cue.step!=null && cue.step<=step() && !cue.triggerObjectId && !cue.afterObjectId)schedule(item,index,cue)
    }
  }
  function trigger(id:string){
    if(!enabled() || !presentation())return false
    let handled=false
    for(const item of objects.value){
      const matching=[...(item.playback?.cues??[]).entries()].filter(([,cue])=>cue.triggerObjectId===id)
      if(!matching.length || !visible(item))continue
      cancelClocks(item.id);state(item.id).skipped=false
      for(const [index,cue] of matching)schedule(item,index,cue,true)
      handled=true
    }
    return handled
  }
  function toggle(id:string){const node=nodes.get(id);if(!node)return;if(node.paused)void play(id);else node.pause()}
  function seekTo(id:string,value:number){const node=nodes.get(id),item=object(id);if(node && item && Number.isFinite(value))seek(node,Math.max(item.playback?.startSeconds??0,Math.min(value,endAt(item,node))))}
  function skip(id:string){cancelClocks(id);requests.set(id,(requests.get(id)??0)+1);state(id).skipped=true;state(id).error='';finish(id)}
  function stopAll(reset=false){
    epoch++;cancelClocks();resumeOnVisible.clear();requestedSeek.clear()
    for(const [id,node] of nodes){node.pause();if(reset)seek(node,object(id)?.playback?.startSeconds??0);state(id).playing=false;state(id).waiting=false}
  }
  function snapshot(){
    const posters:Record<string,string>={}
    for(const [id,node] of nodes){
      if(!(node instanceof HTMLVideoElement) || node.readyState<2 || !node.videoWidth || !node.videoHeight)continue
      try{
        const canvas=document.createElement('canvas'),scale=Math.min(1,1600/node.videoWidth)
        canvas.width=Math.max(1,Math.round(node.videoWidth*scale));canvas.height=Math.max(1,Math.round(node.videoHeight*scale))
        const context=canvas.getContext('2d');if(!context)continue
        context.drawImage(node,0,0,canvas.width,canvas.height);posters[id]=canvas.toDataURL('image/jpeg',.9)
      }catch(error){console.warn('Video transition frame could not be captured',id,error instanceof Error?error.name:'UnknownError')}
    }
    return posters
  }
  function register(id:string,value:unknown){
    const node=value instanceof HTMLMediaElement?value:null
    if(nodes.get(id)===node)return
    cleanup.get(id)?.();cleanup.delete(id)
    const previous=nodes.get(id);previous?.pause();nodes.delete(id)
    if(!node)return
    nodes.set(id,node)
    const item=object(id),plan=item?.playback
    node.volume=plan?.volume??1;node.muted=plan?.muted??false
    node.loop=plan?.loop??false
    const listeners:Record<string,EventListener>={
      playing:()=>{if(!enabled() || document.hidden){node.pause();return};const current=state(id);if(item && Number.isFinite(node.duration) && endAt(item,node)<=(plan?.startSeconds??0)){node.pause();current.error='原生裁剪窗口超出媒体实际时长，可跳过此媒体。';current.waiting=false;return};current.playing=true;current.waiting=false;current.done=false;current.skipped=false;current.error=''},
      pause:()=>{state(id).playing=false},
      waiting:()=>{if(!node.paused)state(id).waiting=true},
      ended:()=>finish(id),
      error:()=>{state(id).error='媒体加载或解码失败，请重试或下载 PPTX。';state(id).waiting=false;state(id).playing=false},
      loadedmetadata:()=>{state(id).duration=Number.isFinite(node.duration)?node.duration:0;if(item && Number.isFinite(node.duration) && endAt(item,node)<=(plan?.startSeconds??0)){state(id).error='原生裁剪窗口超出媒体实际时长，请下载 PPTX 核对或跳过此媒体。';return};seek(node,requestedSeek.get(id)??plan?.startSeconds??0);requestedSeek.delete(id);applyStep()},
      timeupdate:()=>{state(id).position=node.currentTime;if(node.currentTime<(plan?.startSeconds??0))seek(node,plan!.startSeconds);if(item && Number.isFinite(node.duration) && node.currentTime>=endAt(item,node)){if(plan?.loop)seek(node,plan.startSeconds);else finish(id)}},
    }
    for(const [name,listener] of Object.entries(listeners))node.addEventListener(name,listener)
    cleanup.set(id,()=>{for(const [name,listener] of Object.entries(listeners))node.removeEventListener(name,listener)})
    if(node.readyState>=1)listeners.loadedmetadata!(new Event('loadedmetadata'))
    applyStep()
  }
  function bind(id:string){let callback=callbacks.get(id);if(!callback){callback=(node:unknown)=>register(id,node);callbacks.set(id,callback)}return callback}
  function visibility(){
    if(document.hidden){
      for(const clock of clocks){if(clock.timer!==undefined){clearTimeout(clock.timer);clock.timer=undefined;clock.remaining=Math.max(0,clock.remaining-(performance.now()-clock.started))}}
      for(const [id,node] of nodes)if(!node.paused){resumeOnVisible.add(id);node.pause()}
    }else if(enabled()){
      for(const clock of clocks)arm(clock)
      for(const id of resumeOnVisible)void play(id)
      resumeOnVisible.clear();applyStep()
    }
  }
  const blocking=computed(()=>enabled() && presentation() && objects.value.some(item=>{
    if(!visible(item))return false
    const current=states[item.id]
    if(current?.skipped || current?.done)return false
    const plays=(item.playback?.cues??[]).filter(cue=>cue.action==='play')
    return current?.playing || current?.waiting || !!current?.error || !plays.length || plays.some(cue=>cue.step==null || cue.step<=step())
  }))
  watch(()=>page().id,()=>{stopAll();executed.clear();for(const id of Object.keys(states))delete states[id];applyStep()},{flush:'sync'})
  watch(step,(value,previous)=>{if(value<previous){stopAll(true);executed.clear();for(const current of Object.values(states)){current.done=false;current.skipped=false;current.error=''}};applyStep()},{flush:'post'})
  watch(enabled,value=>{if(!value){stopAll();executed.clear()}else applyStep()},{flush:'sync'})
  onMounted(()=>{document.addEventListener('visibilitychange',visibility);applyStep()})
  onBeforeUnmount(()=>{disposed=true;stopAll();for(const release of cleanup.values())release();cleanup.clear();nodes.clear();document.removeEventListener('visibilitychange',visibility)})
  return {states,blocking,objects,bind,toggle,play,skip,trigger,stopAll,snapshot,seekTo}
}
