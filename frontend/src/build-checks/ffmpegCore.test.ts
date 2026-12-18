/**
 * The FFmpeg.wasm core must load under \@ffmpeg/ffmpeg's worker, and a stale one must not be
 * served (2026-12-05).
 *
 * Every browser extraction aborted with "`Module.mainScriptUrlOrBlob` was supplied but
 * `mainScriptUrlOrBlob` not included in INCOMING_MODULE_JS_API". Emscripten emits that check
 * (`ignoredModuleProp`) only when ASSERTIONS is on, the default for an -O0 link
 * (https://github.com/emscripten-core/emscripten/blob/main/src/settings.js, ASSERTIONS and
 * INCOMING_MODULE_JS_API), and the worker always passes mainScriptUrlOrBlob. f11913c6d linked
 * with -O3, but the dev stack kept serving the -O0 core already on disk, because
 * `scripts/build-ffmpeg.js` only checked that the files existed. These pin both halves.
 */
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import {
  UNLOADABLE_MARKER,
  buildInputsHash,
  isCurrent,
  unusableReasons,
} from '../../scripts/build-ffmpeg.js';

const FRONTEND = resolve(__dirname, '..', '..');
const LINK_SCRIPT = join(FRONTEND, 'ffmpeg-wasm-build/build-scripts/ffmpeg-wasm.sh');
const DOCKERFILES = ['Dockerfile.prod'];

/** The tokens of the `CONF_FLAGS=( ... )` array, comments dropped. */
function linkFlags(): string[] {
  const body = /^CONF_FLAGS=\(\n([\s\S]*?)^\)/m.exec(readFileSync(LINK_SCRIPT, 'utf8'))?.[1];
  expect(body, 'CONF_FLAGS=( ... ) not found in ffmpeg-wasm.sh').toBeDefined();
  return (body ?? '')
    .split('\n')
    .flatMap((line) => (line.split('#', 1)[0] ?? '').trim().split(/\s+/))
    .filter(Boolean);
}

describe('the FFmpeg.wasm link', () => {
  it('is optimised, so ASSERTIONS (and the INCOMING_MODULE_JS_API abort) are off', () => {
    const flags = linkFlags();
    const levels = flags.filter((f) => /^-O[0-3sz]$/.test(f));
    expect(levels.length).toBeGreaterThan(0);
    expect(levels.at(-1)).not.toBe('-O0');
    expect(flags.filter((f) => f.startsWith('-sASSERTIONS') && f !== '-sASSERTIONS=0')).toEqual([]);
  });

  it.each(DOCKERFILES)('%s links the core through that script, adding no -O0', (dockerfile) => {
    const text = readFileSync(join(FRONTEND, dockerfile), 'utf8');
    expect(text).toMatch(/COPY \S*build-scripts\/ffmpeg-wasm\.sh \/src\/build\.sh/);
    const run = /bash -x \/src\/build\.sh([\s\S]*?)-o dist\/esm\/ffmpeg-core\.js/.exec(text)?.[1];
    expect(run, 'core link step not found').toBeDefined();
    expect(run ?? '').not.toMatch(/-O0|ASSERTIONS/);
  });
});

describe('scripts/build-ffmpeg.js trusts only a loadable, current core', () => {
  const dirs: string[] = [];
  const tmp = () => {
    const dir = mkdtempSync(join(tmpdir(), 'ot-ffmpeg-core-'));
    dirs.push(dir);
    return dir;
  };
  afterEach(() => dirs.splice(0).forEach((d) => rmSync(d, { recursive: true, force: true })));

  function core(js: string): string {
    const dir = tmp();
    // 68,520 B: the size of the working -O3 core (2026-12-05).
    writeFileSync(join(dir, 'ffmpeg-core.js'), 'x'.repeat(68_520) + js);
    writeFileSync(join(dir, 'ffmpeg-core.wasm'), Buffer.alloc(1_500_000));
    return dir;
  }

  it('rejects a core that aborts on mainScriptUrlOrBlob and accepts one that does not', () => {
    // The exact call Emscripten 6.0.13 emitted in the -O0 core served on 2026-12-05.
    expect(unusableReasons(core(`\n  ${UNLOADABLE_MARKER};\n`))).toHaveLength(1);
    expect(unusableReasons(core('\nModule["mainScriptUrlOrBlob"];\n'))).toEqual([]);
  });

  it('rejects missing or truncated files', () => {
    expect(unusableReasons(tmp())).toHaveLength(2);
  });

  it('is current only while the stamp matches the hash of the build inputs', () => {
    const frontend = tmp();
    const root = join(frontend, 'ffmpeg-wasm-build');
    mkdirSync(root);
    writeFileSync(join(frontend, 'Dockerfile.prod'), 'FROM x\n');
    mkdirSync(join(root, 'build-scripts'));
    mkdirSync(join(root, 'src'));
    const script = join(root, 'build-scripts/ffmpeg-wasm.sh');
    writeFileSync(script, 'emcc -O0\n');
    const dir = core('');
    expect(isCurrent(dir, root)).toBe(false);
    writeFileSync(join(dir, '.build-inputs.sha256'), `${buildInputsHash(root)}\n`);
    expect(isCurrent(dir, root)).toBe(true);
    writeFileSync(script, 'emcc -O3\n');
    expect(isCurrent(dir, root)).toBe(false);
  });
});
