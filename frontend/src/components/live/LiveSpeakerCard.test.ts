import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import LiveSpeakerCard from '$components/live/LiveSpeakerCard.svelte';
import type { SpeakerChip } from '$lib/live/transcriptModel';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

const generic = { label: 'Speaker 2', state: 'generic' as const };
const suggested: SpeakerChip = {
  speaker: 2,
  firstHeard: 0,
  identity: null,
  suggestion: { profileUuid: 'p-1', confidence: 0.91, band: 'high', margin: 0.2, evidenceS: 8 },
};

describe('LiveSpeakerCard', () => {
  it('offers Confirm and Dismiss for a suggestion and keeps the badge generic', async () => {
    const confirm = vi.fn();
    const dismiss = vi.fn();
    render(LiveSpeakerCard, {
      props: { chip: suggested, display: generic, candidateName: 'Ada Lovelace' },
      events: {
        confirm: (e: CustomEvent) => confirm(e.detail),
        dismiss: (e: CustomEvent) => dismiss(e.detail),
      },
    });

    expect(screen.getByTestId('live-identity-prompt')).toHaveTextContent('Ada Lovelace');
    expect(screen.getByTestId('live-identity-prompt')).toHaveTextContent(/strong voice match/i);
    expect(screen.getByText('Speaker 2')).toBeInTheDocument();

    await fireEvent.click(screen.getByRole('button', { name: /confirm/i }));
    expect(confirm).toHaveBeenCalledWith({ speaker: 2, profileUuid: 'p-1' });
    await fireEvent.click(screen.getByRole('button', { name: /dismiss/i }));
    expect(dismiss).toHaveBeenCalledWith({ speaker: 2, profileUuid: 'p-1' });
  });

  it('shows the percentage only as a tooltip', () => {
    render(LiveSpeakerCard, { props: { chip: suggested, display: generic, candidateName: 'Ada' } });
    const ask = screen.getByText(/might be/i);
    expect(ask.getAttribute('title')).toContain('91');
    expect(ask.textContent).not.toContain('91');
  });

  it('asks nothing when no profile name could be resolved', () => {
    render(LiveSpeakerCard, { props: { chip: suggested, display: generic, candidateName: null } });
    expect(screen.queryByTestId('live-identity-prompt')).toBeNull();
  });

  it('asks to confirm an unconfirmed engine identity, with "Not name" to refuse', () => {
    const chip: SpeakerChip = {
      speaker: 1,
      firstHeard: 0,
      identity: { profileUuid: 'p-1', confidence: 0.95, confirmed: false },
      suggestion: null,
    };
    render(LiveSpeakerCard, {
      props: { chip, display: { label: 'Ada', state: 'unconfirmed' }, candidateName: 'Ada' },
    });
    expect(screen.getByRole('button', { name: /not ada/i })).toBeInTheDocument();
  });

  it('is quiet once the identity is confirmed', () => {
    const chip: SpeakerChip = {
      speaker: 1,
      firstHeard: 0,
      identity: { profileUuid: 'p-1', confidence: 0.95, confirmed: true },
      suggestion: null,
    };
    render(LiveSpeakerCard, {
      props: { chip, display: { label: 'Ada', state: 'confirmed' }, candidateName: 'Ada' },
    });
    expect(screen.queryByTestId('live-identity-prompt')).toBeNull();
  });

  describe('Name this speaker', () => {
    const bare: SpeakerChip = { speaker: 2, firstHeard: 0, identity: null, suggestion: null };
    const profiles = [
      { uuid: 'p-1', name: 'Ada Lovelace' },
      { uuid: 'p-2', name: 'Grace Hopper' },
    ];
    const open = async (extra: Record<string, unknown> = {}) => {
      const name = vi.fn();
      render(LiveSpeakerCard, {
        props: { chip: bare, display: generic, profiles, ...extra },
        events: { name: (e: CustomEvent) => name(e.detail) },
      });
      await fireEvent.click(screen.getByTestId('live-name-speaker-open'));
      return name;
    };

    it('offers the action on a speaker nobody has named', () => {
      render(LiveSpeakerCard, { props: { chip: bare, display: generic, profiles } });
      expect(screen.getByRole('button', { name: 'Name this speaker' })).toBeInTheDocument();
    });

    it('is gone once the user confirmed who it is', () => {
      const chip: SpeakerChip = {
        speaker: 2,
        firstHeard: 0,
        identity: { profileUuid: 'p-1', confidence: 0.9, confirmed: true },
        suggestion: null,
      };
      render(LiveSpeakerCard, { props: { chip, display: generic, profiles } });
      expect(screen.queryByTestId('live-name-speaker-open')).toBeNull();
    });

    it('stays available next to a suggestion, which it does not apply', () => {
      render(LiveSpeakerCard, {
        props: { chip: suggested, display: generic, candidateName: 'Ada Lovelace', profiles },
      });
      expect(screen.getByTestId('live-name-speaker-open')).toBeInTheDocument();
      expect(screen.getByTestId('live-identity-prompt')).toBeInTheDocument();
    });

    it('opens a focused profile search named for the speaker', async () => {
      await open();
      expect(screen.getByRole('group', { name: 'Name for Speaker 2' })).toBeInTheDocument();
      expect(screen.getByRole('combobox')).toHaveFocus();
    });

    it('reports the profile the user picked, and only then', async () => {
      const name = await open();
      await fireEvent.input(screen.getByRole('combobox'), { target: { value: 'hop' } });
      const option = await screen.findByRole('option', { name: 'Grace Hopper' });
      expect(screen.queryByRole('option', { name: 'Ada Lovelace' })).toBeNull();
      expect(name).not.toHaveBeenCalled();
      await fireEvent.click(option);
      expect(name).toHaveBeenCalledWith({ speaker: 2, profileUuid: 'p-2' });
      expect(screen.queryByRole('combobox')).toBeNull();
    });

    it('cancels without reporting anything', async () => {
      const name = await open();
      await fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
      expect(name).not.toHaveBeenCalled();
      expect(screen.getByTestId('live-name-speaker-open')).toBeInTheDocument();
    });
  });
});
