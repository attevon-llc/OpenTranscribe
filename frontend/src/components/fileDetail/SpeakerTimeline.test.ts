import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';

vi.mock('$stores/locale', async () => {
  const { readable } = await import('svelte/store');
  return {
    t: readable((key: string, vars?: Record<string, string>) =>
      vars ? `${key}|${Object.values(vars).join('|')}` : key
    ),
    locale: readable('en'),
  };
});

import SpeakerTimeline from './SpeakerTimeline.svelte';
import type { SpeakerTimelineData } from '$lib/fileDetail/speakerTimeline';

const TIMELINE: SpeakerTimelineData = {
  duration_s: 100,
  speakers: [],
  turns: [
    [0, 10, 1],
    [10, 20, 2],
    [30, 40, 1],
  ],
};

const fillRect = vi.fn();

beforeEach(() => {
  fillRect.mockClear();
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(private cb: (e: unknown[]) => void) {}
      observe() {
        this.cb([{ contentRect: { width: 1000 } }]);
      }
      disconnect() {}
    }
  );
  HTMLCanvasElement.prototype.getContext = vi.fn(() => ({
    scale: vi.fn(),
    fillRect,
    fillStyle: '',
  })) as never;
});

function setup(props: Record<string, unknown> = {}) {
  const onSeek = vi.fn();
  const result = render(SpeakerTimeline, {
    props: {
      timeline: TIMELINE,
      currentTime: 12,
      labelFor: (o: number) => `Speaker ${o}`,
      colorFor: () => 'red',
      ...props,
    },
    events: { seek: onSeek },
  });
  const group = result.getByRole('slider');
  return { ...result, group, onSeek };
}

describe('SpeakerTimeline', () => {
  it('is one labelled, described tab stop', () => {
    const { group, container } = setup();
    expect(group.getAttribute('aria-label')).toBe('speakerTimeline.label');
    expect(group.tabIndex).toBe(0);
    expect(group.getAttribute('aria-valuemin')).toBe('0');
    expect(Number(group.getAttribute('aria-valuemax'))).toBeGreaterThan(0);
    expect(group.getAttribute('aria-valuenow')).toBe('12');
    expect(group.getAttribute('aria-valuetext')).toBeTruthy();
    const hint = container.querySelector(`#${group.getAttribute('aria-describedby')}`);
    expect(hint?.textContent).toBe('speakerTimeline.hint');
  });

  it('draws a bar per turn plus the playhead', () => {
    setup();
    expect(fillRect).toHaveBeenCalledTimes(TIMELINE.turns.length + 1);
  });

  it('jumps to the next and previous turn with the arrow keys and announces it', async () => {
    const { group, onSeek, container } = setup();
    await fireEvent.keyDown(group, { key: 'ArrowRight' });
    expect(onSeek.mock.calls[0]?.[0].detail).toEqual({ time: 30 });
    expect(container.querySelector('[aria-live="polite"]')?.textContent).toBe(
      'speakerTimeline.jumpAnnounce|Speaker 1|00:30'
    );
    await fireEvent.keyDown(group, { key: 'ArrowLeft' });
    expect(onSeek.mock.calls[1]?.[0].detail).toEqual({ time: 10 });
  });

  it('jumps to the first and last turn with Home and End', async () => {
    const { group, onSeek } = setup();
    await fireEvent.keyDown(group, { key: 'End' });
    await fireEvent.keyDown(group, { key: 'Home' });
    expect(onSeek.mock.calls.map((c) => c[0].detail.time)).toEqual([30, 0]);
  });

  it('does nothing past the last turn and ignores other keys', async () => {
    const { group, onSeek } = setup({ currentTime: 35 });
    await fireEvent.keyDown(group, { key: 'ArrowRight' });
    await fireEvent.keyDown(group, { key: 'a' });
    expect(onSeek).not.toHaveBeenCalled();
  });

  it('seeks to a turn start when its bar is clicked', async () => {
    const { container, onSeek } = setup();
    const canvas = container.querySelector('canvas') as HTMLCanvasElement;
    canvas.getBoundingClientRect = () => ({ left: 0, width: 1000 }) as DOMRect;
    await fireEvent.click(canvas, { clientX: 150 });
    expect(onSeek.mock.calls[0]?.[0].detail).toEqual({ time: 10 });
    await fireEvent.click(canvas, { clientX: 250 });
    expect(onSeek).toHaveBeenCalledTimes(1);
  });

  it('shows the speaker and range in a tooltip while hovering a bar', async () => {
    const { container, getByRole } = setup();
    const canvas = container.querySelector('canvas') as HTMLCanvasElement;
    canvas.getBoundingClientRect = () => ({ left: 0, width: 1000 }) as DOMRect;
    await fireEvent.mouseMove(canvas, { clientX: 350 });
    expect(getByRole('tooltip').textContent?.trim()).toBe(
      'speakerTimeline.turnTooltip|Speaker 1|00:30|00:40'
    );
  });
});
