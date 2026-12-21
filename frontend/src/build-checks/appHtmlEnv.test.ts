/**
 * Every `%sveltekit.env.X%` in `app.html` is declared in `src/env.ts`, public and static.
 *
 * DEFECT: SvelteKit 3 renders such a placeholder only for a declared variable and silently
 * renders "" for any other. After the Kit 3 upgrade `/theme.js?v=%sveltekit.env.PUBLIC_THEME_VERSION%`
 * shipped as `/theme.js?v=` in dev and in the built index.html, so the cache-busting digest
 * that lets nginx cache static scripts for a year was gone (found with D-069).
 */
import { describe, it, expect } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

const SRC = path.resolve(__dirname, '..');

describe('app.html environment placeholders', () => {
  it('are each declared public and static in src/env.ts', async () => {
    const html = fs.readFileSync(path.join(SRC, 'app.html'), 'utf8');
    const used = [...html.matchAll(/%sveltekit\.env\.([A-Z0-9_]+)%/g)].map((m) => m[1]);
    expect(used).toContain('PUBLIC_THEME_VERSION');

    const { variables } = await import('../env');
    const declared = variables as Record<string, { public?: boolean; static?: boolean }>;
    for (const name of used) {
      expect(declared[name ?? ''], name).toMatchObject({ public: true, static: true });
    }
  });
});
