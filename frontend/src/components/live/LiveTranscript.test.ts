import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/svelte';
import LiveTranscript from '$components/live/LiveTranscript.svelte';
import { emptyTranscript, reduceTranscript } from '$lib/live/transcriptModel';
import { buildTurnBlocks } from '$lib/live/turnBlocks';
import { frame, word } from '$testMocks/liveFrames';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

const generic = (n: number) => `Speaker ${n}`;
const displays = new Map([[1, { label: 'Speaker 1', state: 'generic' as const }]]);

function stateWith(partialWords: [string, number, number][], rev: number) {
  let state = [
    frame<'turn'>({ type: 'turn', start: 0, end: 60, speaker: 1, provisional: false }),
    frame<'final'>({
      type: 'final',
      utt: 1,
      idx: 0,
      words: [word('Hello', 0, 0.4), word('world', 0.4, 0.8)],
      speaker: null,
      eou: false,
    }),
  ].reduce(reduceTranscript, emptyTranscript());
  state = reduceTranscript(
    state,
    frame<'partial'>({
      type: 'partial',
      utt: 1,
      rev,
      text: partialWords.map(([w]) => w).join(' '),
      words: partialWords.map(([w, s, e]) => word(w, s, e)),
    })
  );
  return state;
}

describe('LiveTranscript', () => {
  it('keeps the committed text node across 20 partial updates (red against re-rendering the block)', async () => {
    let blocks = buildTurnBlocks(stateWith([['how', 0.8, 1]], 1), [], 1);
    const { rerender } = render(LiveTranscript, { props: { blocks, displays, generic } });
    const committed = document.querySelector('.committed');
    const node = committed?.firstChild;
    expect(node?.textContent).toBe('Hello world');

    for (let rev = 2; rev <= 21; rev++) {
      blocks = buildTurnBlocks(
        stateWith(
          [
            ['how', 0.8, 1],
            ['are'.repeat(1), 1, 1.2],
            [`you${rev}`, 1.2, 1.4],
          ],
          rev
        ),
        blocks,
        2
      );
      await rerender({ blocks, displays, generic });
    }
    expect(document.querySelector('.committed')?.firstChild).toBe(node);
    expect(document.querySelector('.committed')?.textContent).toBe('Hello world');
  });

  it('shows the unstable tail in its own span', () => {
    const blocks = buildTurnBlocks(stateWith([['how', 0.8, 1]], 1), [], 1);
    render(LiveTranscript, { props: { blocks, displays, generic } });
    expect(document.querySelector('.tail')?.textContent?.trim()).toBe('how');
  });

  it('is a named log that does not announce itself', () => {
    render(LiveTranscript, { props: { blocks: [], displays, generic } });
    const log = screen.getByRole('log');
    expect(log).toHaveAttribute('aria-live', 'off');
    expect(log).toHaveAccessibleName('Live transcript');
    expect(screen.getByTestId('live-listening')).toHaveTextContent(/listening/i);
  });

  it('shows a pending badge for words whose turn has not arrived', () => {
    const state = reduceTranscript(
      emptyTranscript(),
      frame<'final'>({
        type: 'final',
        utt: 1,
        idx: 0,
        words: [word('Hi', 0, 0.3)],
        speaker: null,
        eou: false,
      })
    );
    const blocks = buildTurnBlocks(state, [], 1);
    render(LiveTranscript, { props: { blocks, displays, generic } });
    expect(screen.getByText('Identifying…')).toBeInTheDocument();
  });
});
