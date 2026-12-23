import type { WebTransition } from '../api/native'

export interface SlideAnimation {
  incoming?: Keyframe[]
  outgoing?: Keyframe[]
  outgoingOnTop?: boolean
  duration: number
}

export function slideAnimation(transition: WebTransition | undefined, reverse = false): SlideAnimation | undefined {
  if (!transition || ['none', 'cut'].includes(transition.effect) || !Number.isFinite(transition.durationMs) || transition.durationMs <= 0) return
  const duration = Math.min(transition.durationMs, 10000)
  const vectors = {left: [-100, 0], right: [100, 0], up: [0, -100], down: [0, 100]} as const
  const vector = vectors[transition.direction] ?? vectors.left
  const [x, y] = vector.map(value => reverse ? -value : value)
  const origin = 'translate(0%, 0%)'
  const destination = `translate(${x}%, ${y}%)`
  const entrance = `translate(${-x}%, ${-y}%)`
  switch (transition.effect) {
    case 'push':
      return {duration, incoming: [{transform: entrance}, {transform: origin}], outgoing: [{transform: origin}, {transform: destination}]}
    case 'cover':
      return {duration, incoming: [{transform: entrance}, {transform: origin}]}
    case 'uncover':
      return {duration, outgoingOnTop: true, outgoing: [{transform: origin}, {transform: destination}]}
    case 'wipe': {
      const hidden = x < 0 ? 'inset(0 0 0 100%)' : x > 0 ? 'inset(0 100% 0 0)' : y < 0 ? 'inset(100% 0 0 0)' : 'inset(0 0 100% 0)'
      return {duration, incoming: [{clipPath: hidden}, {clipPath: 'inset(0 0 0 0)'}]}
    }
    case 'split': {
      const middle = transition.orientation === 'vertical' ? 'inset(0 50% 0 50%)' : 'inset(50% 0 50% 0)'
      return transition.outward !== reverse
        ? {duration, incoming: [{clipPath: middle}, {clipPath: 'inset(0 0 0 0)'}]}
        : {duration, outgoingOnTop: true, outgoing: [{clipPath: 'inset(0 0 0 0)'}, {clipPath: middle}]}
    }
    default:
      return transition.throughBlack
        ? {duration, outgoing: [{opacity: 1, offset: 0}, {opacity: 0, offset: .5}, {opacity: 0, offset: 1}], incoming: [{opacity: 0, offset: 0}, {opacity: 0, offset: .5}, {opacity: 1, offset: 1}]}
        : {duration, incoming: [{opacity: 0}, {opacity: 1}]}
  }
}
