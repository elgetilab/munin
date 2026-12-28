import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { createReadStream, existsSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = dirname(fileURLToPath(import.meta.url))
const pkgDir = (name: string) => join(root, 'node_modules', name)
const version = (name: string) =>
  (JSON.parse(readFileSync(join(pkgDir(name), 'package.json'), 'utf8')) as { version: string }).version

/**
 * Call mode's voice activity detector (@ricky0123/vad-web) loads its model,
 * its audio worklet and the onnxruntime wasm at run time. They are served from
 * the app itself, never a CDN: copied into the build under vad/<versions>/
 * (versioned, because the service worker caches static files by path) and
 * served from node_modules by the dev server. src/lib/voice/vad.ts reads the
 * folder from import.meta.env.VITE_VAD_ASSET_DIR.
 */
function vadAssets(): Plugin {
  const dir = `vad/${version('@ricky0123/vad-web')}-ort${version('onnxruntime-web')}/`
  const files: Record<string, string> = {
    'silero_vad_v5.onnx': join(pkgDir('@ricky0123/vad-web'), 'dist'),
    'vad.worklet.bundle.min.js': join(pkgDir('@ricky0123/vad-web'), 'dist'),
    'ort-wasm-simd-threaded.wasm': join(pkgDir('onnxruntime-web'), 'dist'),
    'ort-wasm-simd-threaded.mjs': join(pkgDir('onnxruntime-web'), 'dist'),
  }
  const types: Record<string, string> = {
    onnx: 'application/octet-stream',
    js: 'text/javascript',
    mjs: 'text/javascript',
    wasm: 'application/wasm',
  }
  return {
    name: 'munin-vad-assets',
    config: () => ({ define: { 'import.meta.env.VITE_VAD_ASSET_DIR': JSON.stringify(dir) } }),
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const path = req.url?.split('?')[0] ?? ''
        const name = path.startsWith(`/${dir}`) ? path.slice(dir.length + 1) : ''
        if (!files[name]) return next()
        res.setHeader('Content-Type', types[name.split('.').pop() ?? ''] ?? 'application/octet-stream')
        createReadStream(join(files[name], name)).pipe(res)
      })
    },
    generateBundle() {
      for (const [name, from] of Object.entries(files)) {
        this.emitFile({ type: 'asset', fileName: dir + name, source: readFileSync(join(from, name)) })
      }
    },
  }
}

/**
 * `vite preview` (the browser tests) sends the policy Caddy sends, from the same
 * file, so a page part it would block fails a test. The image build has no caddy/
 * folder and never runs the preview server.
 */
function chatPolicy(): Record<string, string> {
  const file = join(root, '../caddy/chat-csp.caddy')
  if (!existsSync(file)) return {}
  const policy = /^header Content-Security-Policy "(.+)"$/m.exec(readFileSync(file, 'utf8'))?.[1]
  if (!policy) throw new Error('caddy/chat-csp.caddy: no policy found')
  return { 'Content-Security-Policy': policy.replaceAll('{args[0]}', 'http://auth.localhost') }
}

export default defineConfig({
  preview: { headers: chatPolicy() },
  plugins: [react(), tailwindcss(), vadAssets()],
  build: {
    outDir: '../static/chat',
    emptyOutDir: true,
  },
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:18080',
      '/shared': 'http://127.0.0.1:80',
    },
  },
})
