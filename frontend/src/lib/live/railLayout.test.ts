import { afterEach, describe, expect, it, vi } from 'vitest';
import { WIDE_RAIL_QUERY, watchWideRail } from '$lib/live/railLayout';

const original = window.matchMedia;
afterEach(() => {
  window.matchMedia = original;
});

function fakeQuery(matches: boolean) {
  const listeners = new Set<() => void>();
  const query = {
    matches,
    addEventListener: (_: string, fn: () => void) => listeners.add(fn),
    removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
  };
  window.matchMedia = vi.fn(() => query) as unknown as typeof window.matchMedia;
  return {
    listeners,
    set(next: boolean) {
      query.matches = next;
      listeners.forEach((fn) => fn());
    },
  };
}

describe('watchWideRail', () => {
  it('reports the current width at once and every change after it', () => {
    const fake = fakeQuery(false);
    const seen: boolean[] = [];
    const stop = watchWideRail((wide) => seen.push(wide));
    expect(window.matchMedia).toHaveBeenCalledWith(WIDE_RAIL_QUERY);
    fake.set(true);
    fake.set(false);
    expect(seen).toEqual([false, true, false]);
    stop();
    expect(fake.listeners.size).toBe(0);
  });

  it('assumes the wide layout where matchMedia does not exist', () => {
    // @ts-expect-error -- removing the API is the point of the test
    delete window.matchMedia;
    const seen: boolean[] = [];
    watchWideRail((wide) => seen.push(wide))();
    expect(seen).toEqual([true]);
  });
});
