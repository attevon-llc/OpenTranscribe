#!/usr/bin/env node
/**
 * Smoke test of the compiled FFmpeg.wasm core in a real browser.
 *
 * Loads `static/ffmpeg/ffmpeg-core.{js,wasm}` through @ffmpeg/ffmpeg's own worker, the way
 * `audioExtractionService.ts` does (blob URLs, `FFmpeg.load`, `exec`), then extracts the audio
 * track of a committed MP4 and checks the output is non-empty.
 *
 * What this proves that nothing else does: the core instantiates under the worker's Module
 * properties in Chromium. An ASSERTIONS (-O0) link aborts there on `mainScriptUrlOrBlob`
 * ("not included in INCOMING_MODULE_JS_API", Emscripten settings reference), which the
 * file-level checks in build-ffmpeg.js and the Node matrix in ffmpeg-wasm-build/test cannot see
 * under a real worker. Red proof: link the core without `mainScriptUrlOrBlob` in
 * INCOMING_MODULE_JS_API and this script exits 1.
 *
 * Usage (from frontend/): node scripts/wasm-smoke.mjs
 * Env: OT_WASM_SMOKE_CHROME=<path to a Chromium binary> (default: the installed Chrome channel,
 *      which GitHub's ubuntu runners ship); OT_WASM_SMOKE_CORE_DIR=<dir with the core> to test
 *      another build.
 * Exit codes: 0 pass, 1 the core failed in the browser, 2 prerequisite missing.
 */
import { createServer } from 'node:http';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';

const FRONTEND = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const CORE_DIR = resolve(process.env.OT_WASM_SMOKE_CORE_DIR ?? join(FRONTEND, 'static/ffmpeg'));
const LIB_DIR = join(FRONTEND, 'node_modules/@ffmpeg/ffmpeg/dist/esm');
const FIXTURE = join(FRONTEND, 'ffmpeg-wasm-build/test/fixtures/mp4_aac.mp4');
// The page loads @ffmpeg/ffmpeg from this server (the '/lib/' root), not from Node's resolver.
const LIB_URL = '/lib/index.js';
const TYPES = { '.js': 'text/javascript', '.wasm': 'application/wasm', '.mp4': 'video/mp4' };

/** Maps a request path to a file under one of the three served roots, or null. */
export function resolveRequest(pathname) {
  const roots = { '/ffmpeg/': CORE_DIR, '/lib/': LIB_DIR };
  for (const [prefix, root] of Object.entries(roots)) {
    if (!pathname.startsWith(prefix)) continue;
    const file = resolve(root, pathname.slice(prefix.length));
    return file.startsWith(root + '/') ? file : null;
  }
  return pathname === '/fixture.mp4' ? FIXTURE : null;
}

/** Runs in the page: the production load path, then the production extraction command. */
async function extractInBrowser(libURL) {
  const blobURL = async (url, type) =>
    URL.createObjectURL(new Blob([await (await fetch(url)).arrayBuffer()], { type }));
  const { FFmpeg } = await import(libURL);
  const ffmpeg = new FFmpeg();
  try {
    await ffmpeg.load({
      coreURL: await blobURL('/ffmpeg/ffmpeg-core.js', 'text/javascript'),
      wasmURL: await blobURL('/ffmpeg/ffmpeg-core.wasm', 'application/wasm'),
    });
    await ffmpeg.writeFile(
      'in.mp4',
      new Uint8Array(await (await fetch('/fixture.mp4')).arrayBuffer())
    );
    const exitCode = await ffmpeg.exec([
      '-i',
      'in.mp4',
      '-vn',
      '-c:a',
      'copy',
      '-f',
      'ipod',
      'out.m4a',
    ]);
    const out = await ffmpeg.readFile('out.m4a');
    return { exitCode, bytes: out.length };
  } finally {
    ffmpeg.terminate();
  }
}

async function main() {
  const missing = [
    join(CORE_DIR, 'ffmpeg-core.js'),
    join(CORE_DIR, 'ffmpeg-core.wasm'),
    join(LIB_DIR, 'index.js'),
    FIXTURE,
  ].filter((p) => !existsSync(p));
  if (missing.length > 0) {
    console.error(`wasm-smoke: missing ${missing.join(', ')} (run the frontend build first)`);
    process.exit(2);
  }

  const server = createServer((req, res) => {
    const file = resolveRequest(new URL(req.url ?? '/', 'http://localhost').pathname);
    if (file === null || !existsSync(file)) {
      res.writeHead(file === null && req.url === '/' ? 200 : 404).end();
      return;
    }
    const ext = file.slice(file.lastIndexOf('.'));
    res.writeHead(200, { 'content-type': TYPES[ext] ?? 'application/octet-stream' });
    res.end(readFileSync(file));
  });
  await new Promise((done) => server.listen(0, '127.0.0.1', done));
  const origin = `http://127.0.0.1:${server.address().port}`;

  const executablePath = process.env.OT_WASM_SMOKE_CHROME;
  const browser = await chromium.launch(
    executablePath ? { executablePath } : { channel: 'chrome' }
  );
  let failure = null;
  try {
    const page = await browser.newPage();
    page.on('console', (m) => m.type() === 'error' && console.error(`browser: ${m.text()}`));
    await page.goto(`${origin}/`);
    const result = await Promise.race([
      page.evaluate(extractInBrowser, LIB_URL),
      new Promise((_, no) => setTimeout(() => no(new Error('timed out after 120 s')), 120_000)),
    ]);
    if (result.exitCode !== 0 || result.bytes <= 0) {
      failure = `exec exit ${result.exitCode}, ${result.bytes} bytes`;
    } else {
      console.log(`wasm-smoke: ok, extracted ${result.bytes} bytes of AAC from the committed MP4`);
    }
  } catch (error) {
    failure = error instanceof Error ? error.message : String(error);
  } finally {
    await browser.close();
    server.close();
  }
  if (failure !== null) {
    console.error(`wasm-smoke: FAILED, ${failure}`);
    process.exit(1);
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) await main();
