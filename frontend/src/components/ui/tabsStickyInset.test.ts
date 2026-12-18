import { describe, it, expect } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

/**
 * `<Tabs sticky>` pins itself at `top: -inset`, where a host publishes its scroll padding as
 * `--tabs-sticky-inset`. The property is declared once on `:root` (no inset), so the component
 * needs no `var()` fallback and a host only ever overrides a declared value.
 */
const tabs = fs.readFileSync(path.resolve(__dirname, 'Tabs.svelte'), 'utf8');
const theme = fs.readFileSync(path.resolve(__dirname, '../../styles/theme.css'), 'utf8');

describe('--tabs-sticky-inset', () => {
  it('is declared on :root with the value the fallback had', () => {
    const root = theme.slice(theme.indexOf(':root {'), theme.indexOf("[data-theme='dark']"));
    expect(root).toMatch(/--tabs-sticky-inset:\s*0px;/);
  });

  it('is read by the sticky strip without a fallback', () => {
    expect(tabs).toMatch(/top:\s*calc\(-1 \* var\(--tabs-sticky-inset\)\);/);
    expect(tabs).not.toMatch(/var\(--tabs-sticky-inset\s*,/);
  });
});
