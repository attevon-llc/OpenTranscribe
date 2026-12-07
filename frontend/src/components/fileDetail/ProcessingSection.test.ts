/**
 * The file page's "Processing" section (#1229): collapsed by default like "File details",
 * expands to the step rows, and is absent for a payload without them.
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import type { ProcessingStep } from '$lib/types/media';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLookupLocale()
);

const { fetchStageTimings } = vi.hoisted(() => ({ fetchStageTimings: vi.fn() }));
vi.mock('$lib/api/stageTimings', () => ({ fetchStageTimings }));

import ProcessingSection from './ProcessingSection.svelte';

const STEPS: ProcessingStep[] = [
  {
    step: 'transcription',
    status: 'done',
    recorded: 'full',
    provider: 'local',
    provider_display: 'Whisper',
    model: 'large-v3-turbo',
    where: 'server',
    timing: 'word',
  },
];

describe('ProcessingSection', () => {
  it('starts collapsed and expands to the rows', async () => {
    const { container } = render(ProcessingSection, { steps: STEPS });
    const header = screen.getByRole('button', { name: 'Processing' });
    expect(header.getAttribute('aria-expanded')).toBe('false');
    expect(container.querySelector('.step-row')).toBeNull();

    await fireEvent.click(header);

    expect(header.getAttribute('aria-expanded')).toBe('true');
    const row = container.querySelector('[data-step="transcription"]');
    expect(row?.textContent).toContain('large-v3-turbo');
    expect(row?.textContent).toContain('This server');
  });

  it('renders nothing for a file whose payload has no rows', () => {
    const { container } = render(ProcessingSection, { steps: [] });
    expect(container.querySelector('button')).toBeNull();
  });

  it('mounts the stage waterfall under the steps once a file uuid is given (#1171)', async () => {
    fetchStageTimings.mockResolvedValue([]);
    const { container } = render(ProcessingSection, {
      steps: STEPS,
      fileUuid: 'f-1',
      expanded: true,
    });
    expect(container.querySelector('.stage-waterfall')).not.toBeNull();
    await screen.findByText('No stage timings were recorded for this file.');
    expect(fetchStageTimings).toHaveBeenCalledWith('f-1');
  });

  it('shows no waterfall without a file uuid', () => {
    const { container } = render(ProcessingSection, { steps: STEPS, expanded: true });
    expect(container.querySelector('.stage-waterfall')).toBeNull();
  });
});
