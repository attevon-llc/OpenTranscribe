import { sveltekit } from '@sveltejs/kit/vite';
import { kitConfig } from './kit.config.js';
import { defineConfig, loadEnv } from 'vite';
import { fileURLToPath } from 'url';
import { createHash } from 'crypto';
import { readFileSync } from 'fs';
import path, { dirname } from 'path';
import { visualizer } from 'rollup-plugin-visualizer';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);

const pkg = JSON.parse(readFileSync(path.resolve(__dirname, 'package.json'), 'utf-8'));

/**
 * `static/theme.js` (the render-blocking theme bootstrap) and `static/boot-recovery.js` (the
 * reload-once guard for a failed start-up import) are deliberately external files (so the CSP
 * can omit `script-src 'unsafe-inline'`), which also means Vite never hashes them: nginx serves
 * static `.js` with `expires 1y`, so an unversioned URL can pin a stale copy in a browser cache
 * indefinitely. Hash each file's contents and append the digest as a cache-busting query string
 * in `app.html`, giving it the same change-exactly-when-the-file-changes behaviour as a hashed
 * bundle asset.
 */
function staticScriptVersion(file: string): string {
  return createHash('sha256')
    .update(readFileSync(path.resolve(__dirname, 'static', file)))
    .digest('hex')
    .slice(0, 8);
}

// Consumed by `%sveltekit.env.PUBLIC_*_VERSION%` in src/app.html. SvelteKit only
// substitutes vars carrying the public prefix, so this can never leak a private value.
process.env.PUBLIC_THEME_VERSION = staticScriptVersion('theme.js');
process.env.PUBLIC_BOOT_RECOVERY_VERSION = staticScriptVersion('boot-recovery.js');

/** Dev-server warmup roots: layout/entry, login, file detail. Pinned by build-checks/viteConfig.test.ts. */
export const DEV_WARMUP_CLIENT_FILES = [
  './src/routes/+layout.svelte',
  './src/routes/+page.svelte',
  './src/routes/login/+page.svelte',
  './src/routes/files/*/+page.svelte',
  './src/lib/axios.ts',
] as const;

/** Dependencies the crawler finds only on late routes (the Video.js player). */
export const DEV_OPTIMIZE_DEPS_INCLUDE = [
  '@videojs/html',
  '@videojs/html/video',
  '@videojs/html/audio',
  '@videojs/html/icons',
  '@videojs/html/i18n',
] as const;

/**
 * The engines `--gpu-scale` adds after `ot-engine` (deploy/compose/docker-compose.engine-scale.yml). A live
 * session placed on one of them connects to `/engine/<name>/v1/live`, which reaches that engine,
 * as nginx's `$live_upstream` map does. A key starting with `^` is a RegExp
 * (https://vite.dev/config/server-options#server-proxy).
 */
const LIVE_ENGINE_HOSTS = ['ot-engine-b', 'ot-engine-c', 'ot-engine-d'];
const liveEngineProxies = Object.fromEntries(
  LIVE_ENGINE_HOSTS.map((name) => [
    `^/engine/${name}/`,
    {
      target: `http://${name}:8710`,
      ws: true,
      changeOrigin: false,
      rewrite: (path: string) => path.replace(/^\/engine\/[a-z0-9-]+/, ''),
    },
  ])
);

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => {
  // Load env file based on `mode` in the current directory.
  // Set the third parameter to '' to load all env regardless of the `VITE_` prefix.
  const env = loadEnv(mode, process.cwd(), '');
  // Dev-only override so a second dev server (another checkout, another port) can reach a
  // backend that is not the compose service name, e.g. VITE_API_PROXY_TARGET=http://localhost:5374.
  const apiTarget = env.VITE_API_PROXY_TARGET || 'http://backend:8080';
  const wsTarget = apiTarget.replace(/^http/, 'ws');

  // Bundle-size analysis is opt-in (ANALYZE=true or `--mode analyze`) so normal
  // builds are completely unaffected. Emits dist/stats.html after the build.
  const analyze = process.env.ANALYZE === 'true' || mode === 'analyze';

  return {
    plugins: [
      sveltekit(kitConfig),
      ...(analyze
        ? [
            // adapter-static empties dist/ during finalization (after the Vite
            // sub-builds run), so writing straight to dist/stats.html gets wiped.
            // Emit to a staging dir; build:analyze copies it into dist/ afterward.
            visualizer({
              filename: path.resolve(__dirname, '.bundle-stats/stats.html'),
              gzipSize: true,
              brotliSize: true,
              template: 'treemap',
              emitFile: false,
            }),
          ]
        : []),
    ],
    server: {
      port: 5173,
      // Transform the entry, login and file-detail graphs as soon as the server starts so the
      // first browser request is served from cache instead of stalling on a cold module
      // graph (A16: `#email` never visible in 30 s). Entries are tinyglobby patterns relative to root,
      // so the `[id]` route dir is a `*` (a literal `[id]` is a character class).
      // https://vite.dev/config/server-options#server-warmup
      warmup: {
        clientFiles: [...DEV_WARMUP_CLIENT_FILES],
      },
      proxy: {
        '/health': {
          target: apiTarget,
          changeOrigin: true,
        },
        '/api': {
          target: apiTarget,
          changeOrigin: true,
          rewrite: (path) => path,
          secure: false,
          // Rewrite Location headers on 3xx redirects to use the proxy host
          // instead of the Docker-internal target host (backend:8080).
          // This is the http-proxy equivalent of nginx's `proxy_redirect default`
          // and ensures redirects work correctly when accessed via LAN IP or localhost.
          autoRewrite: true,
          configure: (proxy, _options) => {
            proxy.on('error', (err, _req, _res) => {
              console.log('proxy error', err);
            });
            proxy.on('proxyReq', (proxyReq, req, _res) => {
              console.log('Sending Request:', req.method, req.url);
            });
            proxy.on('proxyRes', (proxyRes, req, _res) => {
              console.log('Received Response from:', req.url, proxyRes.statusCode);
            });
          },
        },
        '/api/ws': {
          target: wsTarget,
          ws: true,
          // Forward the browser's own Host, as nginx does (`Host $http_host`). The backend
          // admits a handshake whose Origin equals the request's own origin, rebuilt from
          // Host; rewriting Host to the target made every origin outside CORS_ORIGINS (a LAN
          // IP, another port) look cross-site and refused it. Never set Origin here: that
          // would let any page through the origin check.
          changeOrigin: false,
          rewrite: (path) => path,
        },
        // The engines `--gpu-scale` adds; Vite matches proxy keys in order, so these come first.
        ...liveEngineProxies,
        // Live transcription socket (issue #69): `/engine/<engine id>/v1/live` is the engine's own
        // WebSocket, as in nginx. Any other id goes to the first engine and the id is dropped.
        // Same Host/Origin rules as `/api/ws`: the engine checks the browser's real Origin
        // against its allow-list, so neither is rewritten.
        '/engine': {
          target: 'http://ot-engine:8710',
          ws: true,
          changeOrigin: false,
          rewrite: (path) => path.replace(/^\/engine\/[a-z0-9-]+/, ''),
        },
        // MinIO proxy for presigned URLs (secure media streaming)
        // Use VITE_MINIO_URL env var for remote dev (e.g., Mac -> Linux server)
        // Default: http://minio:9000 (Docker internal, works when frontend runs in Docker)
        '/minio': {
          target: env.VITE_MINIO_URL || 'http://minio:9000',
          changeOrigin: true,
          rewrite: (path) => path.replace(/^\/minio/, ''),
          // Set Host header to match what MinIO signed the URL with
          headers: {
            Host: 'minio:9000',
          },
        },
        // Flower proxy for dev mode - injects Basic Auth header
        // so browsers don't need to handle credentials in URL (blocked by modern browsers)
        '/flower': {
          target: `http://flower:5555`,
          changeOrigin: true,
          headers: {
            Authorization: `Basic ${Buffer.from(
              `${env.FLOWER_USER || 'admin'}:${env.FLOWER_PASSWORD || 'flower'}`
            ).toString('base64')}`,
          },
        },
        // Embedded docs proxy - mirrors the nginx /docs/ location block
        // Allows offline access to documentation without leaving the app
        '/docs': {
          target: 'http://docs:8080',
          changeOrigin: true,
          rewrite: (path) => path.replace(/^\/docs/, ''),
        },
        // S3 proxy for presigned URLs (thumbnails, media files)
        // Mirrors the nginx /s3/ location block for dev mode parity
        '/s3': {
          target: env.VITE_MINIO_URL || 'http://minio:9000',
          changeOrigin: true,
          rewrite: (path) => path.replace(/^\/s3/, ''),
          headers: {
            Host: 'minio:9000',
          },
        },
      },
      // Add historyApiFallback to handle client-side routing
      fs: {
        // Allow serving files from parent folders, needed for production builds
        allow: ['../'],
      },
    },
    // Ensure proper handling of client-side routing in production
    build: {
      outDir: 'dist',
      assetsDir: 'assets',
      // Sourcemaps ONLY in dev/preview — shipping them to production exposes
      // the entire source tree (variable names, API endpoints, error messages,
      // business logic) to any visitor via DevTools or automated crawlers.
      sourcemap: mode !== 'production',
      rollupOptions: {
        output: {
          manualChunks: undefined,
        },
      },
    },
    define: {
      // Literal, not import.meta.env: Rollup folds `false ? import(...) : x` in every module, but
      // does not inline an exported const across modules (https://vite.dev/config/shared-options.html#define).
      __CLOUD_EDITION__: JSON.stringify(
        (process.env.VITE_DEPLOYMENT_EDITION ?? env.VITE_DEPLOYMENT_EDITION) === 'cloud'
      ),
      'import.meta.env.PROD': JSON.stringify(mode === 'production'),
      'import.meta.env.DEV': JSON.stringify(mode !== 'production'),
      // Build identity, so the bundle knows which version of itself it is. Without
      // this the About dialog could only report the *backend* version, which makes a
      // stale cached tab indistinguishable from a current one for users and support.
      // The timestamp is what discriminates two builds of the same release.
      __APP_VERSION__: JSON.stringify(pkg.version),
      __BUILD_TIME__: JSON.stringify(new Date().toISOString()),
      // Commit the bundle was built from. Only the prod image is told (Dockerfile.prod
      // ARG GIT_SHA); the Vite dev server stays 'unknown' on purpose, because dev
      // bind-mounts this code while the backend image's baked sha lags it.
      __GIT_SHA__: JSON.stringify(process.env.GIT_SHA?.trim() || 'unknown'),
    },
    optimizeDeps: {
      // Pre-bundle the player up front. Discovered late (only when the file-detail route
      // loads), Vite re-bundles and may reload the page mid-test; `include` avoids that pass
      // (https://vite.dev/guide/dep-pre-bundling).
      include: [...DEV_OPTIMIZE_DEPS_INCLUDE],
      exclude: ['@ffmpeg/ffmpeg', '@ffmpeg/util'],
    },
    worker: {
      format: 'es', // Required for FFmpeg.wasm worker threads
    },
  };
});
