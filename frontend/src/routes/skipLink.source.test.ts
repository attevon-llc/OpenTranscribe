/**
 * WCAG 2.4.1 Bypass Blocks (issue #785): the skip link is the first focusable element in the
 * app shell, targets the main landmark, and that landmark can take programmatic focus. A
 * source check because the layout is too wired to mount here.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const layout = readFileSync(resolve(__dirname, '+layout.svelte'), 'utf8');
const appContent = readFileSync(resolve(__dirname, '../components/app/AppContent.svelte'), 'utf8');
const localesDir = resolve(__dirname, '../lib/i18n/locales');

describe('skip to content link', () => {
  it('is the first interactive element of the app shell', () => {
    const shell = layout.slice(layout.indexOf('class="app"'));
    expect(shell.indexOf('class="skip-link"')).toBeGreaterThan(-1);
    expect(shell.indexOf('class="skip-link"')).toBeLessThan(shell.indexOf('<ToastContainer'));
    expect(shell.indexOf('class="skip-link"')).toBeLessThan(shell.indexOf('<Navbar'));
  });

  it('points at the main landmark', () => {
    expect(layout).toMatch(/<a href="#main-content" class="skip-link">/);
    expect(appContent).toMatch(/<main id="main-content" tabindex="-1"/);
  });

  it('stays in the focus order (never display:none or visibility:hidden)', () => {
    const rule = layout.slice(layout.indexOf('.skip-link {'), layout.indexOf('.skip-link:focus'));
    expect(rule).not.toMatch(/display:\s*none|visibility:\s*hidden/);
  });

  it('has a label in every locale', () => {
    const files = readdirSync(localesDir).filter((f) => f.endsWith('.json'));
    expect(files).toHaveLength(12);
    for (const f of files) {
      const json = JSON.parse(readFileSync(resolve(localesDir, f), 'utf8'));
      expect(json['a11y.skipToContent'], f).toBeTruthy();
    }
  });
});
