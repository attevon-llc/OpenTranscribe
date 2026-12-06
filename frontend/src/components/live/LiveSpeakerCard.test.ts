import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import LiveSpeakerCard from '$components/live/LiveSpeakerCard.svelte';
import type { SpeakerChip } from '$lib/live/transcriptModel';

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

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
});
