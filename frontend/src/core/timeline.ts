import type { Catalog, Page } from './types'

type WireTimeline = NonNullable<Page['timeline']>
type Timeline = {initialHidden:NonNullable<WireTimeline['initialHidden']>;steps:NonNullable<WireTimeline['steps']>}
type Target = Timeline['initialHidden'][number]
const key = (target: Target) => `${target.kind}:${target.id}`

// Resolve current package targets against current editable elements, including unsaved edits.
export function timelineFor(page: Page, catalog: Catalog): Timeline {
  const groups = new Map<number, Timeline['steps'][number]['animations']>()
  const hidden: Target[] = []
  for (const binding of catalog.layoutEntrances[page.layoutId] ?? []) {
    const [kind, id] = binding.target.split(':')
    const targets: Target[] = kind === 'slot' ? page.elements.filter(e => e.slotId === id && e.visibility !== 'answer').map(e => ({kind:'element',id:e.id})) : [{kind:'decoration',id:id!}]
    const effect = catalog.entranceEffects[binding.effect]
    if (!effect) throw new Error('入场动画效果缺失')
    const actions = groups.get(binding.order) ?? []
    for (const target of targets) { hidden.push(target); actions.push({target,operation:'enter',effect}) }
    if (actions.length) groups.set(binding.order, actions)
  }
  const steps: Timeline['steps'] = [...groups].sort((a,b) => a[0]-b[0]).map(([order,animations]) => ({id:`entrance_${order}`,trigger:'click',animations}))
  if (page.elements.some(e => e.visibility === 'answer')) {
    const animations: Timeline['steps'][number]['animations'] = []
    for (const e of page.elements) {
      if (e.visibility === 'always') continue
      const target: Target = {kind:'element',id:e.id}
      if (e.visibility === 'answer') hidden.push(target)
      animations.push({target,operation:e.visibility === 'answer' ? 'show' : 'hide',effect:{id:'answer-reveal',actions:[],durationMs:0,delayMs:0,presetID:'1',presetSubtype:'0',webPlayback:'instant',webFidelity:'exact'}})
    }
    steps.push({id:'answer-reveal',trigger:'click',animations})
  }
  return {initialHidden:hidden,steps}
}

export function showTimeline(slide: HTMLElement, timeline: Timeline, count: number, animate = false) {
  const hidden = new Set(timeline.initialHidden.map(key))
  const applied = timeline.steps.slice(0,count)
  for (const step of applied) for (const animation of step.animations) {
    if (animation.operation === 'hide') hidden.add(key(animation.target)); else hidden.delete(key(animation.target))
  }
  const targetNode = (target: Target) => slide.querySelector<HTMLElement>(`[data-${target.kind === 'element' ? 'element' : 'decoration'}-id="${CSS.escape(target.id)}"]`)
  for (const item of slide.querySelectorAll<HTMLElement>('[data-element-id],[data-decoration-id]')) {
    const target: Target = item.dataset.elementId ? {kind:'element',id:item.dataset.elementId} : {kind:'decoration',id:item.dataset.decorationId!}
    item.hidden = hidden.has(key(target))
  }
  if (!animate || matchMedia('(prefers-reduced-motion: reduce)').matches) return
  for (const animation of applied.at(-1)?.animations ?? []) {
    if (animation.operation !== 'enter' || animation.effect.webPlayback !== 'css') continue
    const target = targetNode(animation.target)
    if (!target) throw new Error('动画目标缺失')
    const from: Keyframe = {}, to: Keyframe = {}, transformsFrom: string[] = [], transformsTo: string[] = []
    for (const action of animation.effect.actions ?? []) {
      if (action.property === 'opacity') { from.opacity=action.fromValue; to.opacity=action.toValue }
      if (action.property === 'translateY') { transformsFrom.push(`translateY(${action.fromValue*720}px)`); transformsTo.push(`translateY(${action.toValue*720}px)`) }
      if (action.property === 'scale') { transformsFrom.push(`scale(${action.fromValue})`); transformsTo.push(`scale(${action.toValue})`) }
      if (action.property === 'clipCircle') { from.clipPath='circle(0% at 50% 50%)'; to.clipPath='circle(71% at 50% 50%)' }
    }
    if (transformsFrom.length) { from.transform=transformsFrom.join(' '); to.transform=transformsTo.join(' ') }
    target.animate([from,to],{duration:animation.effect.durationMs,delay:animation.effect.delayMs,fill:'backwards',easing:'linear'})
  }
}
