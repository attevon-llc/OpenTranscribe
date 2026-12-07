/**
 * The active-word highlight: the Range lands on exactly the spoken word, moves only when the word
 * changes, and clears whenever the word cannot be placed exactly.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createWordTimings } from './segmentWords';
import { createWordSync, segmentAtTime } from './wordSync';

const segments = [
  { uuid: 'a', start_time: 0, end_time: 2, text: 'hello brave world' },
  { uuid: 'b', start_time: 2, end_time: 4, text: 'second line' },
];
const timings = createWordTimings([
  {
    uuid: 'a',
    text: 'hello brave world',
    words: [
      [0, 0.6, 0, 5],
      [0.6, 1.2, 6, 11],
      [1.2, 2, 12, 17],
    ],
  },
]);

function fakeHighlighter() {
  return { supported: true, show: vi.fn(), clear: vi.fn(), destroy: vi.fn() };
}

class FakeMedia extends EventTarget {
  paused = true;
  ended = false;
  currentTime = 0;
}

let container: HTMLElement;
let media: FakeMedia;

beforeEach(() => {
  container = document.createElement('div');
  container.innerHTML = `
    <div data-segment-id="a"><div class="segment-text">hello brave world</div></div>
    <div data-segment-id="b"><div class="segment-text">second line</div></div>`;
  document.body.append(container);
  media = new FakeMedia();
});

afterEach(() => {
  container.remove();
});

function sync(over: Partial<Parameters<typeof createWordSync>[0]> = {}) {
  const highlighter = fakeHighlighter();
  const handle = createWordSync({
    media: media as unknown as HTMLMediaElement,
    container,
    segments: () => segments,
    timings: () => timings,
    enabled: () => true,
    highlighter,
    ...over,
  });
  return { handle, highlighter };
}

const seek = (t: number) => {
  media.currentTime = t;
  media.dispatchEvent(new Event('seeked'));
};
const shown = (h: ReturnType<typeof fakeHighlighter>, call = -1) =>
  (h.show.mock.calls.at(call)?.[0] as Range).toString();

describe('createWordSync', () => {
  it('highlights the word being spoken as a Range over the existing text', () => {
    const { highlighter } = sync();
    seek(0.7);
    expect(shown(highlighter)).toBe('brave');
    seek(1.5);
    expect(shown(highlighter)).toBe('world');
  });

  it('does not touch the DOM: no spans are added', () => {
    const before = container.innerHTML;
    sync();
    seek(0.7);
    expect(container.innerHTML).toBe(before);
  });

  it('does not move the highlight again while the same word is still being spoken', () => {
    const { highlighter } = sync();
    seek(0.7);
    seek(0.9);
    expect(highlighter.show).toHaveBeenCalledTimes(1);
  });

  it('clears in a gap, outside any segment words, and when the segment has no words', () => {
    const { highlighter } = sync();
    seek(0.7);
    seek(2.5); // segment b has no words
    expect(highlighter.clear).toHaveBeenCalled();
  });

  it('clears when disabled (search or editing active or the toggle off) and returns on refresh', () => {
    let enabled = true;
    const { handle, highlighter } = sync({ enabled: () => enabled });
    seek(0.7);
    enabled = false;
    handle.refresh();
    expect(highlighter.clear).toHaveBeenCalledTimes(1);
    enabled = true;
    handle.refresh();
    expect(shown(highlighter)).toBe('brave');
  });

  it('does nothing when the browser lacks the Highlight API', () => {
    const highlighter = { ...fakeHighlighter(), supported: false };
    sync({ highlighter });
    seek(0.7);
    expect(highlighter.show).not.toHaveBeenCalled();
  });

  it('clears on destroy', () => {
    const { handle, highlighter } = sync();
    seek(0.7);
    handle.destroy();
    expect(highlighter.clear).toHaveBeenCalled();
  });
});

describe('segmentAtTime', () => {
  it('finds the segment containing the time and none past the end', () => {
    expect(segmentAtTime(segments, 1)?.uuid).toBe('a');
    expect(segmentAtTime(segments, 3)?.uuid).toBe('b');
    expect(segmentAtTime(segments, 9)).toBeUndefined();
  });

  it('finds a long segment that overlaps a later short one', () => {
    const overlapped = [
      { uuid: 'long', start_time: 0, end_time: 10, text: 'x' },
      { uuid: 'short', start_time: 2, end_time: 3, text: 'y' },
    ];
    expect(segmentAtTime(overlapped, 5)?.uuid).toBe('long');
  });
});
