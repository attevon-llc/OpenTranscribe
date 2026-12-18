/**
 * Issue #1131 — the root layout chunk is paid by every page load, so its size is gated.
 * `scripts/check-bundle-budget.mjs` runs on the built output (`postbuild`); this pins the
 * budget helpers and the layout's lazy-loading contract at source level.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  ROOT_LAYOUT_GZIP_BUDGET,
  gzipSize,
  staticImports,
  withinBudget,
} from '../../scripts/check-bundle-budget.mjs';

describe('bundle budget helpers', () => {
  it('accepts a size at the budget and rejects one byte over', () => {
    expect(withinBudget(ROOT_LAYOUT_GZIP_BUDGET)).toBe(true);
    expect(withinBudget(ROOT_LAYOUT_GZIP_BUDGET + 1)).toBe(false);
  });

  it('measures gzip, not raw, size', () => {
    const repetitive = Buffer.from('a'.repeat(10_000));
    expect(gzipSize(repetitive)).toBeLessThan(repetitive.length / 10);
  });
});

describe('root layout static imports', () => {
  const layout = readFileSync(resolve(process.cwd(), 'src/routes/+layout.svelte'), 'utf8');
  const staticImports = layout.match(/^\s*import\s+[^;]*?from\s+['"][^'"]+['"]/gm) ?? [];

  it.each([
    'SettingsModal',
    'FirstRunWizard',
    'QuotaExceededModal',
    'LegalGateModal',
    'IdleTimeoutDialog',
  ])('does not statically import %s', (name) => {
    // The module specifier, not the bare name: the layout legitimately imports the loader
    // helpers (`loadSettingsModal`, ...) that fetch the component on demand.
    expect(staticImports.filter((line) => line.includes(`${name}.svelte`))).toEqual([]);
  });
});

describe('staticImports', () => {
  it('follows static imports but not dynamic ones', () => {
    const src =
      'import{a}from"../chunks/A.js";import"./B.js";const m=()=>import("../chunks/C.js");export{a};';
    expect(staticImports(src)).toEqual(['../chunks/A.js', './B.js']);
  });
});

/**
 * The edition is a `define` literal (https://vite.dev/config/shared-options.html#define), so
 * Rollup folds `false ? import('$lib/cloud/...') : x` and the community build ships no cloud
 * chunks. If either config loses the define, the layout would reference an undefined global.
 */
describe('community build carries no cloud-only chunks', () => {
  const read = (p: string) => readFileSync(resolve(process.cwd(), p), 'utf8');

  it('defines __CLOUD_EDITION__ in both the build and the test config', () => {
    expect(read('vite.config.ts')).toMatch(/__CLOUD_EDITION__:/);
    expect(read('vitest.config.ts')).toMatch(/__CLOUD_EDITION__:/);
  });

  it('gates every dynamic cloud component import on the literal', () => {
    const gated = [
      ['src/routes/+layout.svelte', /!__CLOUD_EDITION__ \|\| !signedIn/],
      ['src/lib/settings/sectionLoaders.ts', /__CLOUD_EDITION__\s*\? load : emptySection/],
    ] as const;
    for (const [file, pattern] of gated) expect(read(file)).toMatch(pattern);
    const loaders = read('src/lib/settings/sectionLoaders.ts');
    const direct = loaders.match(/^\s*\w+: \(\) => import\('\$lib\/cloud/gm) ?? [];
    expect(direct).toEqual([]);
  });

  it('resolves cloud settings sections to an empty component in the community build', async () => {
    const { sectionLoaders } = await import('$lib/settings/sectionLoaders');
    const empty = await import('$components/settings/EmptySection.svelte');
    for (const key of ['billing', 'usage', 'team'] as const) {
      expect((await sectionLoaders[key]()).default).toBe(empty.default);
    }
  });
});
