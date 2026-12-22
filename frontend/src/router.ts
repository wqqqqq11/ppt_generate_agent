import { createRouter, createWebHistory } from 'vue-router'
import ProjectsPage from './pages/ProjectsPage.vue'
import GeneratePage from './pages/GeneratePage.vue'
import EditorPage from './pages/EditorPage.vue'
import PresentPage from './pages/PresentPage.vue'
import TemplatesPage from './pages/TemplatesPage.vue'

export const router = createRouter({ history: createWebHistory(), routes: [
    { path: '/', component: ProjectsPage },
    { path: '/generate', component: GeneratePage },
  { path: '/templates', component: TemplatesPage },
  { path: '/decks/:id', component: EditorPage },
  { path: '/decks/:id/present', component: PresentPage },
  { path: '/:pathMatch(.*)*', redirect: '/' },
] })
