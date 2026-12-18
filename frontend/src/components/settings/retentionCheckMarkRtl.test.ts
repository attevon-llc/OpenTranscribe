import { describe, it, expect } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

/**
 * The confirm checkbox draws its tick as a rotated box with two borders. It mixed a physical
 * offset (`left: 3px`) with a logical border (`border-inline-start: none`): under `dir="rtl"`
 * the box stayed where it was but lost its RIGHT border instead of its left one, so the
 * rotated shape was no longer a tick. A tick does not mirror, so the drawing is pinned to
 * left-to-right and every side is named in that one direction. jsdom cannot lay out, so this
 * reads the style source.
 */
const FILE = path.resolve(__dirname, 'RetentionSettings.svelte');
const SELECTOR = ".confirm-check-label input[type='checkbox']:checked::after";

describe('RetentionSettings confirm check mark in right-to-left languages', () => {
  const src = fs.readFileSync(FILE, 'utf8');
  const style = src.slice(src.indexOf('<style'));
  const start = style.indexOf(`${SELECTOR} {`);
  const rule = style.slice(start, style.indexOf('}', start));

  it('finds the rule', () => {
    expect(start).toBeGreaterThan(-1);
    expect(rule).toMatch(/transform:\s*rotate\(45deg\)/);
  });

  it('pins the drawing to one direction', () => {
    expect(rule).toMatch(/direction:\s*ltr/);
  });

  it('names the offset and the missing border in the same (logical) terms', () => {
    expect(rule).toMatch(/inset-inline-start:\s*3px/);
    expect(rule).toMatch(/border-inline-start:\s*none/);
    expect(rule).not.toMatch(/(?<![\w-])(left|right)\s*:/);
    expect(rule).not.toMatch(/border-(left|right)/);
  });
});
