import { createApp } from 'vue'
import App from './App.vue'
import { router } from './router'
import '@fontsource/noto-sans-sc/400.css'
import '@fontsource/noto-sans-sc/600.css'
import './styles.css'
import './generation.css'
import './editor.css'
import './presentation.css'

createApp(App).use(router).mount('#app')
