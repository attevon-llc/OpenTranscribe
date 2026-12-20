/**
 * Speaker suggestions: an LLM or voice suggestion is shown with its confidence and is never
 * applied by merely being displayed. Only a click on a chip changes the name, and the chip
 * tells the parent so Save becomes available.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: null })
);

import SpeakerSuggestions from './SpeakerSuggestions.svelte';
import type { SpeakerEditorEntry } from '$lib/types/speaker';
import { defined } from '$testMocks/defined';

const entry = (over: Partial<SpeakerEditorEntry> = {}): SpeakerEditorEntry => ({
  uuid: 'sp1',
  name: 'SPEAKER_01',
  show_suggestions_section: true,
  showSuggestions: true,
  total_suggestions: 1,
  has_llm_suggestion: true,
  suggested_name: 'Jane Doe',
  suggestion_source: 'llm_analysis',
  confidence: 0.82,
  ...over,
});

function mount(speaker: SpeakerEditorEntry) {
  const speakerNameChanged = vi.fn();
  const speakerUpdate = vi.fn();
  render(SpeakerSuggestions, {
    props: { speaker },
    events: { speakerNameChanged, speakerUpdate },
  } as never);
  return { speaker, speakerNameChanged, speakerUpdate };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('SpeakerSuggestions', () => {
  it('renders nothing when the speaker has no suggestions section', () => {
    const { container } = render(SpeakerSuggestions, {
      speaker: entry({ show_suggestions_section: false }),
    });

    expect(container.querySelector('.suggestions-section')).toBeNull();
  });

  it('shows the suggestion with its confidence and source, and applies nothing on its own', () => {
    const { speaker, speakerNameChanged, speakerUpdate } = mount(entry());

    expect(screen.getByText('Jane Doe', { exact: false })).toBeInTheDocument();
    expect(screen.getByText('82%')).toBeInTheDocument();
    expect(screen.getByText('Content analysis')).toBeInTheDocument();
    expect(speaker.display_name).toBeUndefined();
    expect(speakerNameChanged).not.toHaveBeenCalled();
    expect(speakerUpdate).not.toHaveBeenCalled();
  });

  it('clicking the AI chip applies the suggested name and tells the parent', async () => {
    const { speaker, speakerNameChanged } = mount(entry());

    await fireEvent.click(screen.getByRole('button', { name: /Jane Doe/ }));

    expect(speaker.display_name).toBe('Jane Doe');
    expect(speakerNameChanged).toHaveBeenCalledTimes(1);
    expect(defined(speakerNameChanged.mock.calls[0])[0].detail).toEqual({
      speakerId: 'sp1',
      newName: 'Jane Doe',
    });
  });

  it('labels a voice-similarity suggestion differently from a content-analysis one', () => {
    mount(entry({ suggestion_source: 'voice_match' }));

    expect(screen.getByText('Voice similarity')).toBeInTheDocument();
    expect(screen.queryByText('Content analysis')).toBeNull();
  });

  it('classes the chip by confidence band', () => {
    const { container } = render(SpeakerSuggestions, { speaker: entry({ confidence: 0.3 }) });

    expect(container.querySelector('.llm-chip')).toHaveClass('low-confidence');
    expect(container.querySelector('.llm-chip')).not.toHaveClass('high-confidence');
  });

  it('lists profile matches with their confidence and applies one through speakerUpdate', async () => {
    const { speaker, speakerUpdate, speakerNameChanged } = mount(
      entry({
        has_llm_suggestion: false,
        profile_suggestions: [
          { name: 'Alice', confidence: 0.9, confidence_percentage: '90%', reason: 'voice' },
        ] as never,
      })
    );

    expect(screen.getByText('90%')).toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: /Alice/ }));

    expect(speaker.display_name).toBe('Alice');
    expect(defined(speakerUpdate.mock.calls[0])[0].detail).toEqual({
      speakerId: 'sp1',
      newName: 'Alice',
    });
    expect(speakerNameChanged).not.toHaveBeenCalled();
  });

  it('applies a metadata hint and shows at most four of them', async () => {
    const hints = ['A', 'B', 'C', 'D', 'E'].map((name) => ({
      name,
      confidence: 0.6,
      source: 'title',
      role: 'host',
    }));
    const { speaker, speakerNameChanged } = mount(
      entry({ has_llm_suggestion: false, metadata_hints: hints as never })
    );

    expect(
      screen.getAllByRole('button').filter((b) => b.classList.contains('metadata-chip'))
    ).toHaveLength(4);
    await fireEvent.click(screen.getByRole('button', { name: /^A/ }));

    expect(speaker.display_name).toBe('A');
    expect(defined(speakerNameChanged.mock.calls[0])[0].detail).toEqual({
      speakerId: 'sp1',
      newName: 'A',
    });
  });

  it('keeps the dropdown closed until the toggle is pressed and pluralises the count', async () => {
    mount(entry({ showSuggestions: false, total_suggestions: 3 }));

    expect(screen.queryByText('Jane Doe', { exact: false })).toBeNull();
    const toggle = screen.getByRole('button', { name: /3 suggestions available/ });
    await fireEvent.click(toggle);

    expect(await screen.findByRole('button', { name: /Jane Doe/ })).toBeInTheDocument();
  });
});
