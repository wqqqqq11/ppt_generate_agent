import { onBeforeUnmount, onMounted, toValue, watch, type MaybeRefOrGetter } from 'vue'

/** Resume native slide timers after transitions, pauses and tab visibility changes. */
export function useSlideAdvance(identity: MaybeRefOrGetter<string>, delay: MaybeRefOrGetter<number | null>, paused: MaybeRefOrGetter<boolean>, advance: () => void) {
  let mounted = false, timer: ReturnType<typeof setTimeout> | undefined
  let remaining: number | null = null, started: number | undefined
  function pause() {
    clearTimeout(timer);timer = undefined
    if (started !== undefined && remaining !== null) remaining = Math.max(0, remaining - (performance.now() - started))
    started = undefined
  }
  function resume() {
    if (!mounted || timer !== undefined || remaining === null || toValue(paused) || document.hidden) return
    started = performance.now()
    timer = setTimeout(() => {
      timer = undefined;started = undefined;remaining = null
      advance()
    }, remaining)
  }
  function visibility() {if (document.hidden) pause();else resume()}
  watch(() => [toValue(identity), toValue(delay)] as const, ([, value]) => {
    pause();remaining = value !== null && Number.isFinite(value) ? Math.max(0, Math.min(value, 2147483647)) : null
    resume()
  }, {immediate: true})
  watch(() => toValue(paused), value => {if (value) pause();else resume()})
  onMounted(() => {mounted = true;document.addEventListener('visibilitychange', visibility);resume()})
  onBeforeUnmount(() => {mounted = false;pause();document.removeEventListener('visibilitychange', visibility)})
}
