import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import LiveSpeakerRail from '$components/live/LiveSpeakerRail.svelte';
import type { SpeakerChip } from '$lib/live/transcriptModel';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

const chips: SpeakerChip[] = [
  { speaker: 2, firstHeard: 3, identity: null, suggestion: null },
  {
    speaker: 1,
    firstHeard: 0,
    identity: null,
    suggestion: { profileUuid: 'p-1', confidence: 0.9, band: 'high', margin: 0.2, evidenceS: 8 },
  },
];
const generic = (n: number) => `Speaker ${n}`;
const props = {
  chips,
  displays: new Map(),
  names: new Map([['p-1', 'Ada Lovelace']]),
  talk: new Map([[1, 30]]),
  generic,
};

const original = window.matchMedia;
afterEach(() => {
  window.matchMedia = original;
});

function width(wide: boolean) {
  window.matchMedia = vi.fn(() => ({
    matches: wide,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })) as unknown as typeof window.matchMedia;
}

describe('LiveSpeakerRail on a wide screen', () => {
  it('lists full cards in speaker order', () => {
    width(true);
    render(LiveSpeakerRail, { props });
    const cards = screen.getAllByTestId(/^live-speaker-\d$/);
    expect(cards.map((c) => c.dataset.testid)).toEqual(['live-speaker-1', 'live-speaker-2']);
    expect(screen.queryByTestId('live-speaker-chip-1')).toBeNull();
  });
});

describe('LiveSpeakerRail on a narrow screen', () => {
  it('lists chips in speaker order and no cards', () => {
    width(false);
    render(LiveSpeakerRail, { props });
    expect(screen.getByTestId('live-speaker-chip-1')).toBeInTheDocument();
    expect(screen.getByTestId('live-speaker-chip-2')).toBeInTheDocument();
    expect(screen.queryByTestId('live-speaker-1')).toBeNull();
  });

  it('marks the chip with a pending identity question', () => {
    width(false);
    render(LiveSpeakerRail, { props });
    expect(screen.getByTestId('live-speaker-chip-1')).toContainElement(
      screen.getByTestId('live-speaker-chip-asking')
    );
  });

  it('opens one speaker card under the strip, and closes it on a second press', async () => {
    width(false);
    render(LiveSpeakerRail, { props });
    await fireEvent.click(screen.getByTestId('live-speaker-chip-1'));
    expect(screen.getByTestId('live-speaker-1')).toBeInTheDocument();
    expect(screen.getByTestId('live-identity-prompt')).toHaveTextContent('Ada Lovelace');
    expect(screen.getByTestId('live-speaker-chip-1')).toHaveAttribute('aria-expanded', 'true');

    await fireEvent.click(screen.getByTestId('live-speaker-chip-2'));
    expect(screen.queryByTestId('live-speaker-1')).toBeNull();
    expect(screen.getByTestId('live-speaker-2')).toBeInTheDocument();

    await fireEvent.click(screen.getByTestId('live-speaker-chip-2'));
    expect(screen.queryByTestId('live-speaker-2')).toBeNull();
  });

  it('passes Confirm from the opened card through', async () => {
    width(false);
    const confirm = vi.fn();
    render(LiveSpeakerRail, { props, events: { confirm: (e: CustomEvent) => confirm(e.detail) } });
    await fireEvent.click(screen.getByTestId('live-speaker-chip-1'));
    await fireEvent.click(screen.getByRole('button', { name: /^confirm$/i }));
    expect(confirm).toHaveBeenCalledWith({ speaker: 1, profileUuid: 'p-1' });
  });
});
