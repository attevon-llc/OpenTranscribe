/**
 * One row of the speaker inbox. The row only reports what the user chose (accept the suggestion,
 * skip, assign to a profile, preview); the parent calls the API. It must show the confidence of
 * a suggestion in its band and must never offer Accept when there is no suggestion.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: null })
);

import SpeakerInboxItem from './SpeakerInboxItem.svelte';
import { audioPlaybackStore } from '$stores/speakers/audioPlaybackStore';
import type { SpeakerInboxItem as Item } from '$lib/types/speakerCluster';
import { defined } from '$testMocks/defined';

const item = (over: Partial<Item> = {}): Item => ({
  speaker_uuid: 'sp1',
  speaker_name: 'Speaker One',
  display_name: null,
  suggested_name: 'Jane Doe',
  suggestion_source: 'voice_match',
  confidence: 0.82,
  media_file_uuid: 'f1',
  media_file_title: 'Interview.mp4',
  media_file_duration: 60,
  cluster_uuid: null,
  cluster_label: null,
  cluster_member_count: 1,
  verified: false,
  predicted_gender: null,
  predicted_age_range: null,
  created_at: null,
  ...over,
});

function mount(props: Record<string, unknown>) {
  const action = vi.fn();
  const preview = vi.fn();
  const prefetch = vi.fn();
  render(SpeakerInboxItem, { props, events: { action, preview, prefetch } } as never);
  return { action, preview, prefetch };
}

beforeEach(() => {
  vi.clearAllMocks();
  audioPlaybackStore.stop();
});

describe('SpeakerInboxItem', () => {
  it('shows the suggestion with its confidence and source', () => {
    mount({ item: item() });

    expect(screen.getByText('Jane Doe')).toBeInTheDocument();
    expect(screen.getByText('82%')).toBeInTheDocument();
    expect(screen.getByText('Voice Match')).toBeInTheDocument();
    expect(screen.getByText('Interview.mp4')).toBeInTheDocument();
  });

  it.each([
    [0.9, 'var(--success-text)'],
    [0.6, 'var(--warning-text)'],
    [0.2, 'var(--error-text)'],
  ])('colours a confidence of %s as %s', (confidence, colour) => {
    mount({ item: item({ confidence }) });

    const badge = screen.getByText(`${Math.round(confidence * 100)}%`).closest('.confidence')!;
    expect(badge.getAttribute('style')).toContain(colour);
  });

  it('hides the confidence for a NaN value', () => {
    mount({ item: item({ confidence: Number.NaN }) });

    expect(screen.queryByText('NaN%')).toBeNull();
  });

  it('accept reports the speaker uuid', async () => {
    const { action } = mount({ item: item() });

    await fireEvent.click(screen.getByRole('button', { name: 'Accept' }));

    expect(action).toHaveBeenCalledTimes(1);
    expect(defined(action.mock.calls[0])[0].detail).toEqual({
      type: 'accept',
      speaker_uuid: 'sp1',
    });
  });

  it('skip reports the speaker uuid', async () => {
    const { action } = mount({ item: item() });

    await fireEvent.click(screen.getByRole('button', { name: 'Skip' }));

    expect(defined(action.mock.calls[0])[0].detail).toEqual({ type: 'skip', speaker_uuid: 'sp1' });
  });

  it('offers no Accept when the matcher produced no suggestion', () => {
    mount({ item: item({ suggested_name: null, suggestion_source: null, confidence: null }) });

    expect(screen.queryByRole('button', { name: 'Accept' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Skip' })).toBeInTheDocument();
  });

  it('assigns to the chosen profile and resets the picker', async () => {
    const { action } = mount({
      item: item({ suggested_name: null }),
      profiles: [
        { uuid: 'p1', name: 'Alice' },
        { uuid: 'p2', name: 'Bob' },
      ],
    });

    const select = screen.getByLabelText('Assign to profile…') as HTMLSelectElement;
    await fireEvent.change(select, { target: { value: 'p2' } });

    expect(defined(action.mock.calls[0])[0].detail).toEqual({
      type: 'assign',
      speaker_uuid: 'sp1',
      profile_uuid: 'p2',
    });
    expect(select.value).toBe('');
  });

  it('shows no profile picker when there are no profiles', () => {
    mount({ item: item() });

    expect(screen.queryByLabelText('Assign to profile…')).toBeNull();
  });

  it('disables every action while one is in progress', () => {
    mount({ item: item(), actionInProgress: true, profiles: [{ uuid: 'p1', name: 'Alice' }] });

    expect(screen.getByRole('button', { name: 'Accept' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Skip' })).toBeDisabled();
    expect(screen.getByLabelText('Assign to profile…')).toBeDisabled();
  });

  it('preview and hover prefetch report the speaker uuid', async () => {
    const { preview, prefetch } = mount({ item: item() });

    const button = screen.getByTitle('Listen to speaker');
    await fireEvent.mouseEnter(button);
    await fireEvent.click(button);

    expect(defined(prefetch.mock.calls[0])[0].detail).toEqual({ speaker_uuid: 'sp1' });
    expect(defined(preview.mock.calls[0])[0].detail).toEqual({ speaker_uuid: 'sp1' });
  });

  it('marks the preview button as playing only for the row whose speaker is playing', () => {
    audioPlaybackStore.play('sp1');
    mount({ item: item() });

    expect(screen.getByTitle('Listen to speaker')).toHaveClass('playing');
  });
});
