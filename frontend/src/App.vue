<script setup lang="ts">
import { ref, onErrorCaptured } from 'vue'
import { RouterView } from 'vue-router'
const error = ref('')
onErrorCaptured((cause) => { error.value = cause.message; return false })
</script>
<template>
  <a class="skip-link" href="#main">跳到主要内容</a>
  <div v-if="error" class="fatal" role="alert"><h1>页面暂时无法显示</h1><p>{{ error }}</p><a href="/">返回工作台</a></div>
  <RouterView v-else />
</template>
