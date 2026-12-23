import assert from 'node:assert/strict'
import test from 'node:test'
import { slideAnimation } from '../src/presentation/transitions.ts'
import type { WebTransition } from '../src/api/native.ts'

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
