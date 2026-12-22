<script setup lang="ts">
import { computed, ref, watch } from 'vue'
const props = defineProps<{ src: string; title: string; thumbnail?: boolean; fit?: boolean; aspect?: number }>()
const failed = ref(false), loaded = ref(false), attempt = ref(0), naturalAspect = ref(0), failureMessage = ref('')
const expectedAspect = computed(() => typeof props.aspect === 'number' && Number.isFinite(props.aspect) && props.aspect > 0 ? props.aspect : undefined)
const previewStyle = computed(() => ({ '--native-preview-ratio': String(expectedAspect.value ?? (naturalAspect.value || 16 / 9)) }))
watch(() => props.src, () => { failed.value = false; loaded.value = false; attempt.value = 0; naturalAspect.value = 0; failureMessage.value = '' })
function imageLoaded(event: Event) {
  const element = event.currentTarget
  if (!(element instanceof HTMLImageElement) || !element.naturalWidth || !element.naturalHeight) { failed.value = true; return }
  naturalAspect.value = element.naturalWidth / element.naturalHeight
  if (expectedAspect.value && Math.abs(naturalAspect.value / expectedAspect.value - 1) > .005) {
    failureMessage.value = '预览图片比例与当前 PPTX 不一致，请重新载入。'
    failed.value = true
    return
  }
  loaded.value = true
}
function retry() { failed.value = false; loaded.value = false; failureMessage.value = ''; attempt.value++ }
</script>
<template>
  <div class="native-slide-preview" :class="{ 'is-thumbnail': thumbnail, 'fit-stage': fit }" :style="previewStyle" :aria-busy="!loaded && !failed">
    <img v-if="!failed" :key="`${src}:${attempt}`" :src="src" :alt="title" :loading="thumbnail ? 'lazy' : 'eager'" decoding="async" @load="imageLoaded" @error="failed = true">
    <span v-if="!loaded && !failed" class="native-preview-loading" role="status">{{ thumbnail ? '加载中' : '正在读取已保存页面…' }}</span>
    <div v-if="failed" class="native-preview-failure" role="alert"><span>{{ thumbnail ? '缩略图暂不可用' : failureMessage || '页面预览读取失败，已保存的 PPTX 仍可下载。' }}</span><button v-if="!thumbnail" type="button" class="secondary compact" @click="retry">重试预览</button></div>
  </div>
</template>
<style scoped>
.native-slide-preview{position:relative;width:100%;min-width:0;aspect-ratio:var(--native-preview-ratio);background:#fff;display:grid;place-items:center;overflow:hidden}.native-slide-preview img{position:absolute;inset:0;display:block;width:100%;height:100%;min-width:0;min-height:0;max-width:100%;max-height:100%;object-fit:contain;object-position:center}.is-thumbnail{border:1px solid var(--line);border-radius:3px}.native-preview-loading{position:absolute;color:var(--muted);font-size:11px;padding:12px;text-align:center}.native-preview-failure{position:absolute;inset:0;padding:20px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:14px;color:var(--muted);font-size:12px;text-align:center;overflow:auto}.is-thumbnail .native-preview-failure{padding:12px;font-size:10px}
.fit-stage{height:100%;min-height:0;aspect-ratio:auto;background:transparent}.fit-stage .native-preview-loading,.fit-stage .native-preview-failure{color:#d4e1da}
</style>
