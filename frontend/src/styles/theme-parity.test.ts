/**
 * Theme-parity guards (issue #746 — icon buttons invisible in one theme).
 *
 * Two defects were found by source audit and are pinned here, because both are
 * pure-CSS failures that no rendering test in jsdom can observe (jsdom does not
 * implement the cascade well enough to compute `getComputedStyle` across an
 * external stylesheet plus Svelte-scoped component CSS).
 *
 * 1. The theme is applied as `data-theme="dark"` on <html> plus `theme-dark` on
 *    <body> (see `src/stores/app/theme.js` and `static/theme.js`). No element in the
 *    app is ever given the class `dark`, so every `:global(.dark) …` rule a
 *    component wrote as its dark-mode override was dead code: the light-mode
 *    value stayed applied in dark mode. This scan originally only looked at
 *    `.svelte` files, which is exactly why it missed
 *    `components/upload/upload-shared.css` (a plain, unscoped `.css` file
 *    imported by two components) carrying 7 instances of the same dead
 *    selector — fixed, and the scan now covers `.css` under `src` too.
 *
 * 2. `form-elements.css` repainted `background-color` on `button:focus`. A
 *    browser puts `:focus` on a <button> on mouse-down, so the repaint stuck
 *    after every click, and the selector's specificity (0,2,1) beats the
 *    (0,2,0) that Svelte emits for a scoped single-class rule (`.foo.svelte-HASH`).
 *    Icon buttons styled `.foo { background: <solid>; color: white }` therefore
 *    lost their background once clicked and became a white glyph on
 *    `var(--button-hover)` over a white surface.
 */
import { describe, it, expect } from 'vitest';
import fs from 'fs';
import os from 'os';
import path from 'path';

const SRC = path.resolve(__dirname, '..');

/**
 * Walks `.svelte` AND plain `.css` files — a dead `:global(.dark)` selector is
 * just as dead in an unscoped stylesheet as in component markup, and the
 * `.svelte`-only version of this scan is precisely what let 7 such rules in
 * `components/upload/upload-shared.css` go uncaught (issue #835 investigation).
 * Verified against the tree before that fix: this pattern matches exactly one
 * file, so widening the scan does not flood the suite with unrelated findings.
 */
function themeScannableFiles(dir: string, out: string[] = []): string[] {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, entry.name);
    if (entry.isDirectory()) themeScannableFiles(p, out);
    else if (entry.name.endsWith('.svelte') || entry.name.endsWith('.css')) out.push(p);
  }
  return out;
}

/**
 * Files still carrying the dead selector. They are owned by concurrent branches
 * and could not be edited from the #746 branch without a guaranteed conflict.
 * The list is asserted to be exact in BOTH directions below, so it cannot rot
 * silently: removing the selector from one of these files fails the test until
 * the entry is deleted too.
 */
const KNOWN_DEAD_DARK_SELECTOR_FILES: string[] = [
  // EMPTY, and that is the point: every file that once carried the dead
  // `:global(.dark)` selector has now been migrated or deleted. Retiring the
  // last two entries took two independent v0.6.0 branches, which is why this
  // list existed at all — it let each one leave without waiting on the other.
  //
  // `routes/+page.svelte` left this list when its hand-rolled modal chrome was
  // replaced by BaseModal (#739): the dead `:global(.dark)` rules went with it.
  // `components/upload/FileUploader.svelte` left in #751: its three `:global(.dark)`
  // rules were migrated to `:global([data-theme='dark'])`.
  // `components/search/SearchTranscriptModal.svelte` left in #755, which deleted
  // the file outright (consolidated into
  // `components/transcript/TranscriptViewModal.svelte`, which never used it).
  //
  // The assertion below is exact in BOTH directions, so this cannot rot: a new
  // `:global(.dark)` anywhere under src/ now fails the suite immediately rather
  // than being absorbed by an allowlist entry.
];

describe('dark-mode selector convention', () => {
  const offenders = themeScannableFiles(SRC)
    .filter((f) => fs.readFileSync(f, 'utf8').includes(':global(.dark)'))
    .map((f) => path.relative(SRC, f).split(path.sep).join('/'))
    .sort();

  it('uses [data-theme=dark] — `.dark` is never applied to any element', () => {
    expect(offenders).toEqual([...KNOWN_DEAD_DARK_SELECTOR_FILES].sort());
  });

  it('has at least one migrated component, so the convention is actually in use', () => {
    const migrated = themeScannableFiles(SRC).filter((f) =>
      fs.readFileSync(f, 'utf8').includes(":global([data-theme='dark'])")
    );
    expect(migrated.length).toBeGreaterThan(20);
  });
});

/**
 * `:global(...)` is Svelte syntax: only a component `<style>` block is compiled, so in a plain `.css`
 * file it ships verbatim, the selector is invalid, and the browser drops the WHOLE rule. Two dark
 * overrides in `components/upload/upload-shared.css` were dead this way (proved by fetching the
 * served module from the Vite dev server) while a test pinned one of them as the chip's dark style.
 * Comments are stripped first: a note may quote the syntax.
 */
function plainCssUsingGlobal(dir: string): string[] {
  return themeScannableFiles(dir)
    .filter((f) => f.endsWith('.css'))
    .filter((f) =>
      fs
        .readFileSync(f, 'utf8')
        .replace(/\/\*[\s\S]*?\*\//g, '')
        .includes(':global(')
    );
}

describe('plain .css files carry no :global(), which only a .svelte <style> compiles', () => {
  it('finds none under src', () => {
    expect(plainCssUsingGlobal(SRC).map((f) => path.relative(SRC, f))).toEqual([]);
  });

  it('control: a :global rule in a plain .css fixture is found, one in a comment is not', () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'plain-css-global-'));
    try {
      const dead = path.join(dir, 'dead.css');
      fs.writeFileSync(dead, ":global([data-theme='dark']) .chip { color: red; }\n");
      fs.writeFileSync(path.join(dir, 'note.css'), '/* never write :global(x) here */\n');
      fs.writeFileSync(path.join(dir, 'ok.svelte'), '<style>:global(.x) { color: red; }</style>\n');
      expect(plainCssUsingGlobal(dir)).toEqual([dead]);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });
});

/**
 * Regression fixture for issue #827: the scan used to walk `.svelte` files only, so a dead
 * `:global(.dark)` rule sitting in a plain, unscoped `.css` file (exactly the shape
 * `components/upload/upload-shared.css` had) was structurally invisible to it — not merely
 * unlisted, but a file type the walker never even opened. That real instance has since been
 * fixed (see `KNOWN_DEAD_DARK_SELECTOR_FILES` above, which no longer names it), so nothing in
 * the live tree exercises the `.css` half of `themeScannableFiles` any more. Without a
 * standalone fixture, the glob could regress back to `.svelte`-only and every test above would
 * stay green — there would simply be nothing left in `src` for the blind spot to miss.
 *
 * Verified red against the pre-#827-fix scanner (a `.svelte`-only walk): it returns `[]` for
 * this exact fixture, where `themeScannableFiles` below returns the one `.css` file.
 */
describe('the scan itself sees plain .css files, not just .svelte (issue #827)', () => {
  function withTempDir(run: (dir: string) => void): void {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'theme-parity-css-fixture-'));
    try {
      run(dir);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  }

  it('flags a `:global(.dark)` rule living in a .css-only fixture', () => {
    withTempDir((dir) => {
      const cssFile = path.join(dir, 'dead-in-plain-css.css');
      fs.writeFileSync(cssFile, '.chip :global(.dark) { color: red; }\n');

      const hits = themeScannableFiles(dir).filter((f) =>
        fs.readFileSync(f, 'utf8').includes(':global(.dark)')
      );

      expect(hits).toEqual([cssFile]);
    });
  });

  it('does not widen the scan past stylesheets — a .ts file is never opened', () => {
    withTempDir((dir) => {
      fs.writeFileSync(
        path.join(dir, 'not-a-stylesheet.ts'),
        '// :global(.dark) { color: red; }\n'
      );

      expect(themeScannableFiles(dir)).toEqual([]);
    });
  });
});

describe('global button styling', () => {
  const css = fs.readFileSync(path.join(SRC, 'styles', 'form-elements.css'), 'utf8');
  // Comments are stripped before rule-splitting: the explanatory note added for
  // #746 quotes the removed selector, and a naive split would read the prose as
  // part of the next rule's selector and re-report the very defect it documents.
  const cssNoComments = css.replace(/\/\*[\s\S]*?\*\//g, '');

  it('never repaints a bare button background on :focus', () => {
    const rules = cssNoComments.match(/([^{}]+)\{([^{}]*)\}/g) ?? [];
    const offending = rules.filter((rule) => {
      const [selector, body] = [rule.slice(0, rule.indexOf('{')), rule.slice(rule.indexOf('{'))];
      if (!/\bbutton\b[^,{]*:focus\b/.test(selector)) return false;
      if (/:focus-visible/.test(selector)) return false;
      return /background(-color)?\s*:/.test(body);
    });
    expect(offending).toEqual([]);
  });

  it('still gives keyboard users a visible focus ring', () => {
    expect(css).toMatch(/button:focus-visible\s*\{[^}]*outline\s*:/);
  });

  it('keeps the hover tint on :hover', () => {
    expect(css).toMatch(
      /button:hover:not\(:disabled\)\s*\{[^}]*background-color:\s*var\(--button-hover\)/
    );
  });
});
