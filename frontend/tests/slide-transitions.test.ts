import assert from 'node:assert/strict'
import test, { type TestContext } from 'node:test'
import { slideAnimation } from '../src/presentation/transitions.ts'
import type { WebTransition } from '../src/api/native.ts'
import { createRenderer, h, nextTick, ref } from 'vue'
import { useNativeMedia } from '../src/composables/useNativeMedia.ts'
import { useSlideAdvance } from '../src/composables/useSlideAdvance.ts'
import type { WebMediaCue, WebPage } from '../src/api/native.ts'

function transition(overrides: Partial<WebTransition> = {}): WebTransition {
  return {effect: 'fade', sourceEffect: 'fade', direction: 'left', orientation: 'horizontal', outward: false, throughBlack: false, durationMs: 800, advanceOnClick: true, advanceAfterMs: null, approximated: false, parameters: {}, ...overrides}
}

test('cut and absent transitions switch without animation', () => {
  assert.equal(slideAnimation(undefined), undefined)
  assert.equal(slideAnimation(transition({effect: 'cut'})), undefined)
  assert.equal(slideAnimation(transition({durationMs: 0})), undefined)
})

test('push moves both pages and reverses direction on previous page', () => {
  const native = transition({effect: 'push', direction: 'left'})
  const forward = slideAnimation(native)!
  assert.equal(forward.incoming?.[0]?.transform, 'translate(100%, 0%)')
  assert.equal(forward.outgoing?.[1]?.transform, 'translate(-100%, 0%)')
  const backward = slideAnimation(native, true)!
  assert.equal(backward.incoming?.[0]?.transform, 'translate(-100%, 0%)')
  assert.equal(backward.outgoing?.[1]?.transform, 'translate(100%, 0%)')
  assert.equal(backward.duration, 800)
})

test('uncover retains the departing page above its destination', () => {
  const plan = slideAnimation(transition({effect: 'uncover', direction: 'up'}))!
  assert.equal(plan.outgoingOnTop, true)
  assert.equal(plan.incoming, undefined)
  assert.equal(plan.outgoing?.[1]?.transform, 'translate(0%, -100%)')
})

test('wipe reveals the page without moving its text and images', () => {
  const plan = slideAnimation(transition({effect: 'wipe', direction: 'right'}))!
  assert.equal(plan.incoming?.[0]?.clipPath, 'inset(0 100% 0 0)')
  assert.equal(plan.incoming?.[1]?.clipPath, 'inset(0 0 0 0)')
  assert.equal(plan.outgoing, undefined)
})

test('black fade fully hides the old page before revealing the new page', () => {
  const plan = slideAnimation(transition({throughBlack: true}))!
  assert.deepEqual(plan.outgoing?.[1], {opacity: 0, offset: .5})
  assert.deepEqual(plan.incoming?.[1], {opacity: 0, offset: .5})
})

test('vertical outward split opens from the centre and reverses on return', () => {
  const native = transition({effect: 'split', orientation: 'vertical', outward: true})
  assert.equal(slideAnimation(native)?.incoming?.[0]?.clipPath, 'inset(0 50% 0 50%)')
  assert.equal(slideAnimation(native, true)?.outgoingOnTop, true)
  assert.equal(slideAnimation(native, true)?.outgoing?.[1]?.clipPath, 'inset(0 50% 0 50%)')
})

class FakeMedia extends EventTarget {
  paused=true;ended=false;readyState=1;duration=10;currentTime=0;volume=1;muted=false;loop=false
  error:null=null;rejectPlay=false;playCalls=0;pauseCalls=0
  play(){this.playCalls++;if(this.rejectPlay)return Promise.reject(new DOMException('User gesture required','NotAllowedError'));this.paused=false;this.dispatchEvent(new Event('playing'));return Promise.resolve()}
  pause(){this.pauseCalls++;this.paused=true;this.dispatchEvent(new Event('pause'))}
  load(){this.dispatchEvent(new Event('loadedmetadata'))}
}

function cue(overrides:Partial<WebMediaCue>={}):WebMediaCue{return {action:'play',step:0,triggerObjectId:null,afterObjectId:null,delayMs:0,fromSeconds:null,...overrides}}

function mountMedia(t:TestContext,cues:WebMediaCue[],options:{automatic?:boolean;rejectPlay?:boolean}={}){
  const documentEvents=Object.assign(new EventTarget(),{hidden:false})
  const originals=new Map<string,PropertyDescriptor|undefined>()
  for(const [name,value] of Object.entries({document:documentEvents,HTMLMediaElement:FakeMedia})){
    originals.set(name,Object.getOwnPropertyDescriptor(globalThis,name));Object.defineProperty(globalThis,name,{configurable:true,value})
  }
  const page=ref<WebPage>({id:'p1',title:'Native media',backgroundUrl:'background.png',warnings:[],transition:transition(),objects:[{id:'2',kind:'video',name:'观察视频',frame:{x:10,y:10,w:60,h:60},mediaUrl:'/owned/video',playback:{cues,volume:1,muted:false,loop:false,startSeconds:0,endSeconds:null,warnings:[]}}]})
  const step=ref(0),enabled=ref(true),advanced=ref(0)
  let player!:ReturnType<typeof useNativeMedia>
  const renderer=createRenderer<any,any>({
    createElement:()=>({children:[]}),createText:()=>({children:[]}),createComment:()=>({children:[]}),
    insert:(child,parent)=>parent.children.push(child),remove:()=>{},patchProp:()=>{},setText:()=>{},setElementText:()=>{},parentNode:()=>null,nextSibling:()=>null,
  })
  const app=renderer.createApp({setup(){
    player=useNativeMedia(()=>page.value,()=>step.value,()=>enabled.value,()=>true)
    if(options.automatic)useSlideAdvance(()=>page.value.id,()=>100,()=>!enabled.value || step.value<2 || player.blocking.value,()=>advanced.value++)
    return ()=>h('div')
  }})
  app.mount({children:[]})
  const node=new FakeMedia();node.rejectPlay=!!options.rejectPlay
  player.bind('2')(node)
  t.after(()=>{app.unmount();for(const [name,descriptor] of originals){if(descriptor)Object.defineProperty(globalThis,name,descriptor);else Reflect.deleteProperty(globalThis,name)}})
  return {player,node,step,enabled,advanced,documentEvents,app}
}

test('automatic advance waits for object steps and media end',async t=>{
  t.mock.timers.enable({apis:['setTimeout']})
  const context=mountMedia(t,[cue()],{automatic:true})
  await nextTick()
  assert.equal(context.node.playCalls,1)
  t.mock.timers.tick(1000);assert.equal(context.advanced.value,0)
  context.node.ended=true;context.node.dispatchEvent(new Event('ended'));await nextTick()
  assert.equal(context.player.blocking.value,false)
  t.mock.timers.tick(1000);assert.equal(context.advanced.value,0)
  context.step.value=2;await nextTick()
  t.mock.timers.tick(99);assert.equal(context.advanced.value,0)
  t.mock.timers.tick(1);assert.equal(context.advanced.value,1)
})

test('autoplay rejection keeps manual recovery and skipping available',async t=>{
  const {player,node}=mountMedia(t,[cue()],{rejectPlay:true})
  await nextTick()
  assert.match(player.states['2'].error,/点击播放/)
  assert.equal(player.blocking.value,true)
  node.rejectPlay=false;await player.play('2')
  assert.equal(player.states['2'].playing,true)
  player.skip('2')
  assert.equal(node.paused,true)
  assert.equal(player.blocking.value,false)
})

test('leaving a page cancels delayed starts and stops existing media',async t=>{
  t.mock.timers.enable({apis:['setTimeout']})
  const {player,node,enabled}=mountMedia(t,[cue({delayMs:500})])
  enabled.value=false;await nextTick()
  t.mock.timers.tick(1000);assert.equal(node.playCalls,0)
  assert.equal(node.paused,true)
  assert.equal(player.blocking.value,false)
})

test('one object trigger retains both delayed play and stop commands',async t=>{
  t.mock.timers.enable({apis:['setTimeout']})
  const {player,node}=mountMedia(t,[cue({step:null,triggerObjectId:'7',delayMs:10}),cue({action:'stop',step:null,triggerObjectId:'7',delayMs:20})])
  assert.equal(node.playCalls,0)
  assert.equal(player.trigger('7'),true)
  t.mock.timers.tick(10);assert.equal(node.playCalls,1)
  t.mock.timers.tick(10);await nextTick()
  assert.equal(node.paused,true)
  assert.equal(player.blocking.value,false)
})

test('hidden tabs pause sound and visible tabs resume the same position',async t=>{
  const {node,documentEvents}=mountMedia(t,[cue()])
  await nextTick();node.currentTime=4
  documentEvents.hidden=true;documentEvents.dispatchEvent(new Event('visibilitychange'))
  assert.equal(node.paused,true)
  documentEvents.hidden=false;documentEvents.dispatchEvent(new Event('visibilitychange'));await nextTick()
  assert.equal(node.playCalls,2)
  assert.equal(node.currentTime,4)
})
