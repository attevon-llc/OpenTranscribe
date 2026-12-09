/**
 * The notices on the transcription step for what the engine did differently from what was
 * asked: custom vocabulary sent to Whisper, vocabulary not applied, an English-only model
 * asked for another language. Real English copy, so a missing key shows up as a key.
 */
import { describe, it, expect, vi } from 'vitest';
import { render } from '@testing-library/svelte';
import type { ProcessingStep } from '$lib/types/media';

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import ProcessingProvenance from './ProcessingProvenance.svelte';

function step(overrides: Partial<ProcessingStep> & Pick<ProcessingStep, 'step'>): ProcessingStep {
  return {
    status: 'done',
    recorded: 'full',
    provider: null,
    provider_display: null,
    model: null,
    where: null,
    timing: null,
    ...overrides,
  };
}

describe('ProcessingProvenance run notices', () => {
  const engineRow = (overrides: Partial<ProcessingStep>) =>
    step({
      step: 'transcription',
      provider_display: 'Whisper',
      model: 'whisper-large-v3@r',
      where: 'server',
      ...overrides,
    });

  it('explains a job with custom vocabulary being sent to Whisper', () => {
    const { container } = render(ProcessingProvenance, {
      steps: [engineRow({ routing: 'auto_vocabulary' })],
    });
    const note = container.querySelector('[data-routing="auto_vocabulary"]');
    expect(note?.textContent).toContain('Whisper');
    expect(note?.textContent).not.toContain('asrRouting.notice');
  });

  it('says custom vocabulary was not applied', () => {
    const { container } = render(ProcessingProvenance, {
      steps: [engineRow({ asr_warnings: ['vocabulary_not_applied'] })],
    });
    expect(
      container.querySelector('[data-warning="vocabulary_not_applied"]')?.textContent
    ).toContain('Custom vocabulary was not applied: the chosen model cannot use it');
  });

  it('names the language an English-only model was asked for', () => {
    const { container } = render(ProcessingProvenance, {
      steps: [engineRow({ asr_warnings: ['language_forced:fr'] })],
    });
    expect(container.querySelector('[data-warning="language_forced:fr"]')?.textContent).toContain(
      'This model only supports English; the file was transcribed in English instead of French'
    );
  });

  it('shows no warning notice when none was reported or the code is unknown', () => {
    const { container } = render(ProcessingProvenance, {
      steps: [engineRow({ asr_warnings: ['something_new'] })],
    });
    expect(container.querySelector('[data-warning]')).toBeNull();
  });
});
