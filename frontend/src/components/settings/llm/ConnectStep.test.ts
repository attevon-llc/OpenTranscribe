/**
 * The Connect step's required marker. `FormField required` draws the asterisk itself, so a
 * translated label that already ends in one showed "Base URL **".
 */
import { describe, it, expect, vi } from 'vitest';
import { readdirSync, readFileSync } from 'node:fs';
import { render } from '@testing-library/svelte';
import { OPENAI } from '$testMocks/llmCatalog';
import { formForProvider } from '$lib/settings/llmConfigForm';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import ConnectStep from './ConnectStep.svelte';

describe('ConnectStep labels', () => {
  it('marks the base URL as required once', () => {
    const form = formForProvider(OPENAI, 'x');
    const { container } = render(ConnectStep, {
      props: { provider: OPENAI, form, editing: null, isAdmin: false },
    });
    const label = container.querySelector('label[for="base-url"]');
    expect(label?.textContent?.trim()).toMatch(/^Base URL\s?\*$/);
  });

  it('keeps the asterisk out of every locale: the field and the summary add their own', () => {
    const dir = 'src/lib/i18n/locales';
    const files = readdirSync(dir).filter((f) => f.endsWith('.json'));
    expect(files).toHaveLength(12);
    for (const file of files) {
      const copy = JSON.parse(readFileSync(`${dir}/${file}`, 'utf8')) as Record<string, string>;
      expect(copy['llm.baseUrl'], file).not.toMatch(/\*\s*$/);
    }
  });
});
