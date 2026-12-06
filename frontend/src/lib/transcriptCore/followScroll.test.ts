import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { get } from 'svelte/store';
import { createFollowScroll } from '$lib/transcriptCore/followScroll';

type Scroller = HTMLElement & { scrollTo: ReturnType<typeof vi.fn> };

interface Geometry {
  scrollTop: number;
  scrollHeight: number;
  clientHeight: number;
}

/** jsdom does no layout; give the container the geometry a scrolling region would have. */
function scroller(g: Geometry): Scroller {
  const el = document.createElement('div');
  document.body.append(el);
  for (const key of ['scrollTop', 'scrollHeight', 'clientHeight'] as const) {
    Object.defineProperty(el, key, {
      configurable: true,
      get: () => g[key],
      set: (v: number) => {
        g[key] = v;
      },
    });
  }
  el.getBoundingClientRect = () => new DOMRect(0, 0, 300, g.clientHeight);
  const scrollTo = vi.fn((opts: ScrollToOptions) => {
    g.scrollTop = opts.top ?? g.scrollTop;
  });
  Object.defineProperty(el, 'scrollTo', { configurable: true, value: scrollTo });
  return el as unknown as Scroller;
}

function userScrollTo(el: HTMLElement, g: Geometry, top: number) {
  el.dispatchEvent(new WheelEvent('wheel', { deltaY: top < g.scrollTop ? -100 : 100 }));
  g.scrollTop = top;
  el.dispatchEvent(new Event('scroll'));
}

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  document.body.innerHTML = '';
});

describe('live mode', () => {
  const geometry = (): Geometry => ({ scrollTop: 900, scrollHeight: 1000, clientHeight: 100 });

  it('starts following and stays at the bottom as lines arrive', async () => {
    const g = geometry();
    const el = scroller(g);
    const follow = createFollowScroll({ container: el, mode: 'live' });
    expect(get(follow.state)).toEqual({ following: true, newCount: 0 });
    g.scrollHeight = 1200;
    follow.lineAdded();
    await vi.advanceTimersByTimeAsync(20);
    expect(el.scrollTo).toHaveBeenCalledWith({ top: 1200, behavior: 'auto' });
    follow.destroy();
  });

  it('detaches when the user scrolls up and then counts new lines instead of scrolling', async () => {
    const g = geometry();
    const el = scroller(g);
    const follow = createFollowScroll({ container: el, mode: 'live' });
    userScrollTo(el, g, 500);
    expect(get(follow.state).following).toBe(false);
    el.scrollTo.mockClear();
    follow.lineAdded();
    follow.lineAdded();
    follow.lineAdded();
    await vi.advanceTimersByTimeAsync(20);
    expect(get(follow.state)).toEqual({ following: false, newCount: 3 });
    expect(el.scrollTo).not.toHaveBeenCalled();
    follow.destroy();
  });

  it('attaches again when the user scrolls back to within 48 px of the bottom', () => {
    const g = geometry();
    const el = scroller(g);
    const follow = createFollowScroll({ container: el, mode: 'live' });
    userScrollTo(el, g, 500);
    follow.lineAdded();
    userScrollTo(el, g, 840);
    expect(get(follow.state)).toEqual({ following: false, newCount: 1 });
    userScrollTo(el, g, 851);
    expect(get(follow.state)).toEqual({ following: false, newCount: 1 });
    userScrollTo(el, g, 852);
    expect(get(follow.state)).toEqual({ following: true, newCount: 0 });
    follow.destroy();
  });

  it('ignores scrolls the controller caused itself', async () => {
    const g = geometry();
    const el = scroller(g);
    const follow = createFollowScroll({ container: el, mode: 'live' });
    g.scrollHeight = 1300;
    follow.lineAdded();
    await vi.advanceTimersByTimeAsync(20);
    g.scrollTop = 1200;
    el.dispatchEvent(new Event('scroll'));
    expect(get(follow.state).following).toBe(true);
    follow.destroy();
  });

  it('resume() jumps to live, clears the count and follows again', () => {
    const g = geometry();
    const el = scroller(g);
    const follow = createFollowScroll({ container: el, mode: 'live' });
    userScrollTo(el, g, 100);
    follow.lineAdded();
    follow.resume();
    expect(get(follow.state)).toEqual({ following: true, newCount: 0 });
    expect(el.scrollTo).toHaveBeenLastCalledWith({ top: 1000, behavior: 'auto' });
    follow.destroy();
  });

  it('pause() detaches for a keyboard user who cannot scroll the region', () => {
    const el = scroller(geometry());
    const follow = createFollowScroll({ container: el, mode: 'live' });
    follow.pause();
    expect(get(follow.state).following).toBe(false);
    follow.destroy();
  });

  it('treats PageUp as scrolling away', () => {
    const el = scroller(geometry());
    const follow = createFollowScroll({ container: el, mode: 'live' });
    el.dispatchEvent(new KeyboardEvent('keydown', { key: 'PageUp' }));
    expect(get(follow.state).following).toBe(false);
    follow.destroy();
  });

  it('does not treat a bare scroll event as a user action', () => {
    const g = geometry();
    const el = scroller(g);
    const follow = createFollowScroll({ container: el, mode: 'live' });
    g.scrollTop = 100;
    el.dispatchEvent(new Event('scroll'));
    expect(get(follow.state).following).toBe(true);
    follow.destroy();
  });
});

describe('playback mode', () => {
  function segment(el: HTMLElement, top: number): HTMLElement {
    const seg = document.createElement('div');
    seg.getBoundingClientRect = () => new DOMRect(0, top, 300, 40);
    el.append(seg);
    return seg;
  }

  it('puts the active segment one third down the viewport, not centred', () => {
    const g = { scrollTop: 0, scrollHeight: 5000, clientHeight: 300 };
    const el = scroller(g);
    const seg = segment(el, 700);
    const follow = createFollowScroll({
      container: el,
      mode: 'playback',
      prefersReducedMotion: () => false,
    });
    follow.follow(seg);
    expect(el.scrollTo).toHaveBeenCalledWith({ top: 700 - 100, behavior: 'smooth' });
    follow.destroy();
  });

  it('uses instant scrolling under reduced motion', () => {
    const g = { scrollTop: 0, scrollHeight: 5000, clientHeight: 300 };
    const el = scroller(g);
    const follow = createFollowScroll({
      container: el,
      mode: 'playback',
      prefersReducedMotion: () => true,
    });
    follow.follow(segment(el, 700));
    expect(el.scrollTo).toHaveBeenCalledWith({ top: 600, behavior: 'auto' });
    follow.destroy();
  });

  it('does not move while detached, and a click (resume) brings it back to the target', () => {
    const g = { scrollTop: 0, scrollHeight: 5000, clientHeight: 300 };
    const el = scroller(g);
    const seg = segment(el, 700);
    const follow = createFollowScroll({
      container: el,
      mode: 'playback',
      getTarget: () => seg,
      prefersReducedMotion: () => true,
    });
    userScrollTo(el, g, 40);
    expect(get(follow.state).following).toBe(false);
    follow.follow(seg);
    expect(el.scrollTo).not.toHaveBeenCalled();
    follow.resume();
    expect(get(follow.state).following).toBe(true);
    expect(el.scrollTo).toHaveBeenCalledTimes(1);
    follow.destroy();
  });

  it('counts no lines: newCount belongs to live mode', () => {
    const g = { scrollTop: 0, scrollHeight: 5000, clientHeight: 300 };
    const el = scroller(g);
    const follow = createFollowScroll({ container: el, mode: 'playback' });
    userScrollTo(el, g, 40);
    follow.lineAdded();
    expect(get(follow.state).newCount).toBe(0);
    follow.destroy();
  });

  it('removes its listeners on destroy', () => {
    const g = { scrollTop: 0, scrollHeight: 5000, clientHeight: 300 };
    const el = scroller(g);
    const follow = createFollowScroll({ container: el, mode: 'playback' });
    follow.destroy();
    userScrollTo(el, g, 40);
    expect(get(follow.state).following).toBe(true);
  });
});
