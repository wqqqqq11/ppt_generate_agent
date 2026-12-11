<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRouter, RouterLink } from 'vue-router'
import { Search, Plus, Presentation, Clock3, ArrowUpRight, BookOpen, RefreshCw } from '@lucide/vue'
import Brand from '../components/Brand.vue'
import { api, message, post } from '../api/client'
import type { DeckSummary, Doc } from '../core/types'
const router = useRouter()
const decks = ref<DeckSummary[]>([]), loading = ref(true), creating = ref(false), error = ref(''), search = ref('')
let createKey = crypto.randomUUID()
const filtered = computed(() => decks.value.filter(deck => `${deck.title}${deck.subject}${deck.grade}`.includes(search.value.trim())))
async function load() { loading.value = true; error.value = ''; try { decks.value = await api('/decks') } catch (cause) { error.value = message(cause) } finally { loading.value = false } }
async function create() { creating.value = true; error.value = ''; try { const doc = await post<Doc>('/decks', { idempotencyKey: createKey }); createKey = crypto.randomUUID(); await router.push(`/decks/${doc.docId}`) } catch (cause) { error.value = message(cause) } finally { creating.value = false } }
function date(value: string) { return new Date(value).toLocaleString('zh-CN', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) }
onMounted(() => { load(); document.querySelector<HTMLElement>('#main')?.focus() })
</script>
<template>
  <div class="workspace-shell">
    <aside class="workspace-sidebar">
      <Brand />
      <nav aria-label="主要导航">
        <RouterLink to="/" class="nav-active"><Presentation :size="19" aria-hidden="true" />我的课件</RouterLink>
      </nav>
    </aside>
    <main id="main" tabindex="-1" class="projects-main"><header class="project-heading"><div><p class="quiet-label">教学准备，从这里继续</p><h1>我的课件</h1><p class="muted">管理课件内容、修改记录和导出文件。</p></div><div class="project-create-actions"><button class="secondary" :disabled="creating" @click="create">{{ creating ? '正在创建…' : '创建教学样本' }}</button><RouterLink class="primary" to="/generate"><Plus :size="18" aria-hidden="true" />生成教学课件</RouterLink></div></header>
      <section class="sample-notice"><BookOpen :size="22" aria-hidden="true" /><div><strong>从教学需求开始备课</strong><p>输入课题、学段和课堂目标，可附上参考资料，确认教学大纲后生成课件。</p></div></section>
      <div class="list-toolbar"><label class="search-field"><Search :size="18" aria-hidden="true" /><input v-model="search" type="search" aria-label="搜索课件" placeholder="搜索课件名称、学科或年级"></label><span class="muted small">{{ decks.length }} 份课件</span><button class="icon-button" aria-label="刷新课件列表" :disabled="loading" @click="load"><RefreshCw :size="17" /></button></div>
      <div v-if="error" class="error-banner" role="alert">{{ error }}<button class="text-button" @click="load">重新加载</button></div>
      <div v-if="loading" class="loading-state" role="status"><span class="spinner"></span>正在加载课件…</div>
      <section v-else-if="!decks.length && !error" class="empty-state"><div class="empty-icon"><Presentation :size="32" aria-hidden="true" /></div><h2>你的第一份课件，从这里开始</h2><p>描述这节课的教学需求，生成后预览、修改并导出 PPTX。</p><RouterLink class="primary" to="/generate">生成教学课件</RouterLink><button class="text-button" :disabled="creating" @click="create">创建教学样本</button></section>
      <section v-else-if="filtered.length" class="deck-grid" aria-label="课件列表"><RouterLink v-for="deck in filtered" :key="deck.id" :to="`/decks/${deck.id}`" class="deck-card"><div class="deck-cover"><span>{{ deck.subject }} / {{ deck.grade }}</span><strong>{{ deck.title.split('：')[0] }}</strong><small>{{ deck.pageCount }} 页</small></div><div class="deck-card-info"><div><h2>{{ deck.title }}</h2><p><Clock3 :size="13" aria-hidden="true" />{{ date(deck.updatedAt) }}<span>修订 {{ deck.revision }}</span></p></div><ArrowUpRight :size="18" aria-hidden="true" /></div></RouterLink></section>
      <div v-else-if="!error" class="empty-state"><h2>没有匹配的课件</h2><p>试试其他名称、学科或年级。</p><button class="secondary" @click="search=''">清除搜索</button></div>
    </main>
  </div>
</template>
