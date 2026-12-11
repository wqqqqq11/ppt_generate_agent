import { createRouter, createWebHistory } from 'vue-router'
import ProjectsPage from './pages/ProjectsPage.vue'
import GeneratePage from './pages/GeneratePage.vue'
import EditorPage from './pages/EditorPage.vue'

export const router = createRouter({ history: createWebHistory(), routes: [
    { path: '/', component: ProjectsPage },
    { path: '/generate', component: GeneratePage },
  { path: '/decks/:id', component: EditorPage },
  { path: '/:pathMatch(.*)*', redirect: '/' },
] })
