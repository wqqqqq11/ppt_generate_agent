import { defineConfig, type Plugin } from 'vite'
import vue from '@vitejs/plugin-vue'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { fileURLToPath, URL } from 'node:url'

function fontLicense(): Plugin {
  return {
    name: 'bundle-font-license',
    apply: 'build',
    generateBundle() {
      const require = createRequire(import.meta.url)
      this.emitFile({
        type: 'asset',
        fileName: 'licenses/Noto-Sans-SC-LICENSE.txt',
        source: readFileSync(require.resolve('@fontsource/noto-sans-sc/LICENSE'), 'utf8'),
      })
    },
  }
}

export default defineConfig({
  plugins: [vue(), fontLicense()],
  server: { port: 5173, strictPort: true, proxy: { '/api': 'http://127.0.0.1:8000' } },
  build: { rollupOptions: { input: {
    main: fileURLToPath(new URL('./index.html', import.meta.url)),
    render: fileURLToPath(new URL('./render.html', import.meta.url)),
  } } },
})
