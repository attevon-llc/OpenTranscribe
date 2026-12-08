/**
 * Show/hide password toggles must stay in the tab order (WCAG 2.1.1): a keyboard user who cannot
 * reach the toggle cannot check what they typed. Only roving-tabindex menu items may opt out.
 */
import { describe, it, expect } from 'vitest';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';

function svelteFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory()
      ? svelteFiles(path)
      : path.endsWith('.svelte')
        ? [path]
        : [];
  });
}

describe('interactive buttons are keyboard reachable', () => {
  it('no <button> carries tabindex="-1" unless it is a menu item', () => {
    const offenders = svelteFiles(join(__dirname, '..')).filter((file) => {
      const tags = readFileSync(file, 'utf8').match(/<button\b[^>]*>/g) ?? [];
      return tags.some((tag) => /tabindex="-1"/.test(tag) && !/role="menuitem"/.test(tag));
    });
    expect(offenders).toEqual([]);
  });
});
