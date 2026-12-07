/**
 * Uncertain words: ranges land on exactly the words scoring below 0.5, nothing is drawn while
 * the switch is off, and a word with no score is never called uncertain.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createWordTimings } from './segmentWords';
import { createUncertainWords } from './uncertainWords';

const segments = [
  { uuid: 'a', text: 'hello brave world' },
  { uuid: 'b', text: 'second line' },
];
const timings = createWordTimings([
  {
    uuid: 'a',
    text: 'hello brave world',
    words: [
      [0, 0.6, 0, 5, 0.9],
      [0.6, 1.2, 6, 11, 0.31],
      [1.2, 2, 12, 17, 0.49],
    ],
  },
  {
    uuid: 'b',
    text: 'second line',
    words: [
      [2, 3, 0, 6],
      [3, 4, 7, 11, 0.5],
    ],
  },
]);

function fakeHighlighter(supported = true) {
  return { supported, showAll: vi.fn(), clear: vi.fn(), destroy: vi.fn() };
}

let container: HTMLElement;

beforeEach(() => {
  container = document.createElement('div');
  container.innerHTML = `
    <div data-segment-id="a"><div class="segment-text">hello brave world</div></div>
    <div data-segment-id="b"><div class="segment-text">second line</div></div>`;
  document.body.append(container);
});

afterEach(() => container.remove());

function make(over: { enabled?: boolean; supported?: boolean } = {}) {
  const highlighter = fakeHighlighter(over.supported);
  const handle = createUncertainWords({
    container,
    segments: () => segments,
    timings: () => timings,
    enabled: () => over.enabled ?? true,
    highlighter,
  });
  return { highlighter, handle };
}

describe('createUncertainWords', () => {
  it('underlines exactly the words scored below 0.5', () => {
    const { highlighter, handle } = make();
    handle.refresh();
    const ranges = highlighter.showAll.mock.calls[0]?.[0] as Range[];
    expect(ranges.map((range) => range.toString())).toEqual(['brave', 'world']);
  });

  it('draws nothing while the switch is off', () => {
    const { highlighter, handle } = make({ enabled: false });
    handle.refresh();
    expect(highlighter.showAll).not.toHaveBeenCalled();
    expect(highlighter.clear).toHaveBeenCalled();
  });

  it('does nothing in a browser without the Custom Highlight API', () => {
    const { highlighter, handle } = make({ supported: false });
    handle.refresh();
    expect(highlighter.showAll).not.toHaveBeenCalled();
  });

  it('skips a segment that is not rendered', () => {
    container.querySelector('[data-segment-id="a"]')?.remove();
    const { highlighter, handle } = make();
    handle.refresh();
    expect(highlighter.showAll).toHaveBeenCalledWith([]);
  });

  it('releases the registration on destroy', () => {
    const { highlighter, handle } = make();
    handle.destroy();
    expect(highlighter.destroy).toHaveBeenCalled();
  });
});
