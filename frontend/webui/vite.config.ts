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
 * The build works under any path, so nothing in it may begin at the root of the
 * site. Vite is told so for what it names itself (renderBuiltUrl below). The fonts
 * and logos under /shared are not part of the build, and Vite leaves their addresses
 * in the CSS alone: they are made relative to the CSS file here. index.html keeps its
 * rooted addresses, where the server puts the path in front (src/lib/base.ts).
 */
function relativeSharedFiles(): Plugin {
  return {
    name: 'munin-relative-shared-files',
    generateBundle(_options, bundle) {
      for (const file of Object.values(bundle)) {
        if (file.type !== 'asset' || !file.fileName.endsWith('.css')) continue;
        const up = '../'.repeat(file.fileName.split('/').length - 1) || './'
        const css = typeof file.source === 'string' ? file.source : new TextDecoder().decode(file.source)
        file.source = css.replace(/url\((\s*["']?)\/(?!\/)/g, `url($1${up}`)
        if (/url\(\s*["']?\//.test(file.source)) throw new Error(`${file.fileName}: an address that begins at the root`)
      }
    },
  }
}

/**
 * `vite preview` also shows the page as a host application does, under /munin/, for
 * the browser tests: the host takes its path off, and the gateway behind it writes the
 * path into index.html and answers only for files it has and for pages
 * (docs/adr/0016-embedded-mode.md, D7). The gateway itself has its own tests.
 */
const HOST_PATH = '/munin/'
function underHostPath(): Plugin {
  const pages = /^\/(?:$|(?:c|knowledge|compute|jobs|demo)(?:\/|$))/
  const files = /^\/(?:assets|shared|vad|icons|demo)\/./
  return {
    name: 'munin-under-host-path',
    configurePreviewServer(server) {
      const built = join(root, server.config.build.outDir)
      server.middlewares.use((req, res, next) => {
        const url = req.url ?? ''
        const hosted = url.startsWith(HOST_PATH)
        // /shared is not in the build, so the preview has to be told about it anyway.
        if (!hosted && !url.startsWith('/shared/')) return next()
        const inner = hosted ? url.slice(HOST_PATH.length - 1) : url
        const path = inner.split('?')[0]
        if (files.test(path)) {
          const file = path.startsWith('/shared/') ? join(root, '../static', path) : join(built, path)
          if (path.includes('..') || !existsSync(file)) {
            res.statusCode = 404
            return res.end()
          }
          if (path.startsWith('/shared/')) {
            res.setHeader('Content-Type', path.endsWith('.js') ? 'text/javascript' : path.endsWith('.svg') ? 'image/svg+xml' : 'application/octet-stream')
            return void createReadStream(file).pipe(res)
          }
          req.url = inner
          return next()
        }
        if (!pages.test(path)) {
          res.statusCode = 404
          return res.end()
        }
        res.setHeader('Content-Type', 'text/html')
        res.setHeader('Cache-Control', 'no-store')
        for (const [name, value] of Object.entries(chatPolicy())) res.setHeader(name, value)
        res.end(readFileSync(join(built, 'index.html'), 'utf8')
          .replace('<meta name="munin-base" content="/">', `<meta name="munin-base" content="${HOST_PATH}">`)
          .replace('<meta name="munin-embedded" content="0">', '<meta name="munin-embedded" content="1">')
          .replace(/(src|href)="\/(?!\/)/g, `$1="${HOST_PATH}`))
      })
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
  // No proxy: the preview is for tests, whose answers are all made up. A request that
  // slips past them must not reach a retrieval service that runs on this machine.
  preview: { headers: chatPolicy(), proxy: {} },
  plugins: [react(), tailwindcss(), vadAssets(), relativeSharedFiles(), underHostPath()],
  experimental: {
    // Scripts and styles find their parts from where they are themselves.
    renderBuiltUrl: (_file, { hostType }) => (hostType === 'html' ? undefined : { relative: true }),
  },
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
