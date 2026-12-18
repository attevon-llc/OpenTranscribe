import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render } from '@testing-library/svelte';

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import Page from './+page.svelte';

/**
 * The kit page is the record of the base components: the styling A/B tool photographs it in
 * light, dark and `ar` (RTL), so a base component that is not on it has no examples at all.
 * jsdom applies no theme or direction, so this file pins only what it can prove: each base
 * component has its section, with the states the captures rely on.
 */
function section(container: HTMLElement, name: string): HTMLElement {
  const el = container.querySelector<HTMLElement>(`[data-kit-section="${name}"]`);
  if (!el) throw new Error(`the kit page has no "${name}" section`);
  return el;
}

afterEach(cleanup);

describe('ui-kit fixture: one section per base component', () => {
  it('shows buttons in their enabled, disabled and busy states', () => {
    const buttons = section(render(Page).container, 'buttons');
    const text = (selector: string) => buttons.querySelector(selector)?.textContent?.trim();
    expect(text('button.btn-primary:not([disabled]):not([aria-busy])')).toBe('common.save');
    expect(text('button.btn-primary[disabled]')).toBe('common.save');
    expect(text('button.btn-primary[aria-busy="true"]')).toBe('common.saving');
  });

  it('shows a text input, an invalid input, a select and a textarea', () => {
    const fields = section(render(Page).container, 'form-fields');
    expect(fields.querySelector('input[type="text"]:not([aria-invalid])')?.id).toBe('kit-input');
    expect(
      fields.querySelector('input[aria-invalid="true"]')?.getAttribute('aria-describedby')
    ).toBe('kit-input-error-text');
    expect(fields.querySelectorAll('select option')).toHaveLength(2);
    expect(fields.querySelector('textarea')?.getAttribute('rows')).toBe('3');
  });

  it('opens the modal from its trigger', async () => {
    const { container } = render(Page);
    expect(document.querySelector('.modal-backdrop')).toBeNull();
    const trigger = section(container, 'confirm').querySelector<HTMLElement>(
      '[data-kit-trigger="confirm-danger"]'
    );
    if (!trigger) throw new Error('the confirm section has no danger trigger');
    await fireEvent.click(trigger);
    expect(document.querySelector('.modal-backdrop [role="alertdialog"]')).not.toBeNull();
  });

  it('shows a table with a header row and body rows', () => {
    const table = section(render(Page).container, 'tables').querySelector('table');
    expect(table?.querySelectorAll('thead th').length).toBeGreaterThan(1);
    expect(table?.querySelectorAll('tbody tr').length).toBeGreaterThan(1);
  });

  it('shows the pager with one enabled and one disabled button', () => {
    const pager = section(render(Page).container, 'pagers').querySelector(
      '[data-testid="cursor-pager"]'
    );
    expect(pager?.querySelectorAll('button[disabled]')).toHaveLength(1);
    expect(pager?.querySelectorAll('button:not([disabled])')).toHaveLength(1);
  });
});
