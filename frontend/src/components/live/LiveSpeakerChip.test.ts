import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import LiveSpeakerChip from '$components/live/LiveSpeakerChip.svelte';
import type { SpeakerChip } from '$lib/live/transcriptModel';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

const chip: SpeakerChip = { speaker: 2, firstHeard: 0, identity: null, suggestion: null };
const display = { label: 'Speaker 2', state: 'generic' as const };

function chipProps(extra: Record<string, unknown> = {}) {
  return { chip, display, talkS: 65, controls: 'card-2', ...extra };
}

describe('LiveSpeakerChip', () => {
  it('shows the badge and the talk time in one button', () => {
    render(LiveSpeakerChip, { props: chipProps() });
    const button = screen.getByTestId('live-speaker-chip-2');
    expect(button).toHaveTextContent('Speaker 2');
    expect(button).toHaveTextContent('1:05');
    expect(button).toHaveAttribute('aria-controls', 'card-2');
    expect(button).toHaveAttribute('aria-expanded', 'false');
  });

  it('asks the rail to open its card when pressed', async () => {
    const toggle = vi.fn();
    render(LiveSpeakerChip, {
      props: chipProps(),
      events: { toggle: (e: CustomEvent) => toggle(e.detail) },
    });
    await fireEvent.click(screen.getByTestId('live-speaker-chip-2'));
    expect(toggle).toHaveBeenCalledWith({ speaker: 2 });
  });

  it('reports an open card to assistive technology', () => {
    render(LiveSpeakerChip, { props: chipProps({ expanded: true }) });
    expect(screen.getByTestId('live-speaker-chip-2')).toHaveAttribute('aria-expanded', 'true');
  });

  it('marks a pending identity question, in words as well as a dot', () => {
    render(LiveSpeakerChip, { props: chipProps({ asking: true }) });
    expect(screen.getByTestId('live-speaker-chip-asking')).toHaveTextContent(
      /voice match waiting to be confirmed/i
    );
  });

  it('is quiet when nothing is pending', () => {
    render(LiveSpeakerChip, { props: chipProps() });
    expect(screen.queryByTestId('live-speaker-chip-asking')).toBeNull();
  });
});
