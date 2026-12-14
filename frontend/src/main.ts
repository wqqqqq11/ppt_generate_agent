import { createApp } from 'vue'
import App from './App.vue'
import { router } from './router'
import './styles.css'
import './generation.css'
import './editor.css'
import './presentation.css'

createApp(App).use(router).mount('#app')
