/** The show / hide control of the API key must be reachable with the keyboard (WCAG 2.1.1). */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import LLMApiKeyField from './LLMApiKeyField.svelte';

describe('LLMApiKeyField', () => {
  it('has a show/hide button in the tab order that reveals the key', async () => {
    const { container } = render(LLMApiKeyField, { props: { value: 'sk-secret' } });
    const toggle = screen.getByRole('button', { name: 'Show API key' });
    expect(toggle.getAttribute('tabindex')).not.toBe('-1');
    const input = container.querySelector('#api-key') as HTMLInputElement;
    expect(input.type).toBe('password');
    await fireEvent.click(toggle);
    expect(input.type).toBe('text');
    expect(screen.getByRole('button', { name: 'Hide API key' })).toBeInTheDocument();
  });
});
