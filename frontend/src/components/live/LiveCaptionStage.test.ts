import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import LiveCaptionStage from '$components/live/LiveCaptionStage.svelte';
import { CAPTION_SIZE_KEY } from '$lib/live/captionPrefs';
import type { SpeakerDisplay } from '$lib/live/speakerDisplay';
import type { TurnBlock } from '$lib/live/turnBlocks';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

function block(over: Partial<TurnBlock>): TurnBlock {
  return {
    key: 'k',
    speaker: 1,
    startS: 0,
    endS: 1,
    committed: '',
    tail: '',
    settled: true,
    lastCommittedId: null,
    relabelsApplied: 0,
    ...over,
  };
}

const displays = new Map<number, SpeakerDisplay>([
  [1, { label: 'Speaker 1', state: 'generic' }],
  [2, { label: 'Ada Lovelace', state: 'confirmed' }],
]);
const generic = (n: number) => `Speaker ${n}`;

function stage(blocks: TurnBlock[], extra: Record<string, unknown> = {}) {
  return render(LiveCaptionStage, { props: { blocks, displays, generic, ...extra } });
}

beforeEach(() => localStorage.clear());

describe('LiveCaptionStage', () => {
  it('is a modal dialog on the dark tokens, with the caption text hidden from screen readers', () => {
    stage([block({ committed: 'hello there' })]);
    const dialog = screen.getByRole('dialog', { name: 'Live captions' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveAttribute('data-theme', 'dark');
    expect(screen.getByText('hello there').closest('[aria-hidden="true"]')).not.toBeNull();
  });

  it('prints the speaker label before the first line of a turn and shows the tail apart', () => {
    stage([
      block({ key: 'a', speaker: 1, committed: 'hi' }),
      block({ key: 'b', speaker: 2, committed: 'hello', tail: 'wor' }),
    ]);
    expect(screen.getByText('Speaker 1:')).toBeInTheDocument();
    expect(screen.getByText('Ada Lovelace:')).toBeInTheDocument();
    expect(screen.getByText('hello').nextElementSibling).toHaveClass('tail');
    expect(screen.getByText(/wor/)).toHaveClass('tail');
  });

  it('shows only the newest two lines', () => {
    const words = Array.from({ length: 30 }, (_, i) => `word${i}`).join(' ');
    stage([block({ committed: words })]);
    expect(document.querySelectorAll('.line')).toHaveLength(2);
    expect(screen.getByText(/word29/)).toBeInTheDocument();
    expect(screen.queryByText(/word0\b/)).toBeNull();
  });

  it('closes from the Exit button and from Escape', async () => {
    const close = vi.fn();
    render(LiveCaptionStage, {
      props: { blocks: [], displays, generic },
      events: { close },
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Exit captions' }));
    expect(close).toHaveBeenCalledTimes(1);
    await fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    expect(close).toHaveBeenCalledTimes(2);
  });

  it('steps the text size, remembers it and stops at the ends', async () => {
    stage([]);
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveClass('size-2');
    await fireEvent.click(screen.getByRole('button', { name: 'Larger text' }));
    expect(dialog).toHaveClass('size-3');
    expect(localStorage.getItem(CAPTION_SIZE_KEY)).toBe('3');
    expect(screen.getByRole('button', { name: 'Larger text' })).toBeDisabled();
    await fireEvent.click(screen.getByRole('button', { name: 'Smaller text' }));
    await fireEvent.click(screen.getByRole('button', { name: 'Smaller text' }));
    expect(dialog).toHaveClass('size-1');
    expect(screen.getByRole('button', { name: 'Smaller text' })).toBeDisabled();
  });

  it('starts at the remembered size', () => {
    localStorage.setItem(CAPTION_SIZE_KEY, '1');
    stage([]);
    expect(screen.getByRole('dialog')).toHaveClass('size-1');
  });
});
