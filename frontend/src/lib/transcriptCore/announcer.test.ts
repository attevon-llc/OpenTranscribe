import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createAnnouncer } from '$lib/transcriptCore/announcer';

/** Every text the polite region has shown, in order (a MutationObserver stand-in via spying on the setter). */
function watch(region: Element): string[] {
  const seen: string[] = [];
  const observer = new MutationObserver(() => seen.push(region.textContent ?? ''));
  observer.observe(region, { childList: true, characterData: true, subtree: true });
  return seen;
}

function region(role: 'status' | 'alert'): HTMLElement {
  const el = document.querySelector<HTMLElement>(`[role="${role}"]`);
  if (!el) throw new Error(`no ${role} region`);
  return el;
}

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  document.body.innerHTML = '';
});

describe('createAnnouncer', () => {
  it('keeps one visually hidden polite status region and one alert region', () => {
    createAnnouncer({ minGapMs: 2000 });
    expect(document.querySelectorAll('[role="status"]')).toHaveLength(1);
    const status = region('status');
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(status).toHaveAttribute('aria-atomic', 'true');
    expect(status).toHaveClass('sr-only');
    expect(region('alert')).toHaveClass('sr-only');
  });

  it('speaks the first message at once', async () => {
    const a = createAnnouncer({ minGapMs: 2000 });
    a.announce('line', 'Hello');
    await vi.advanceTimersByTimeAsync(0);
    expect(region('status').textContent).toBe('Hello');
  });

  it('50 events in one second produce one announcement in that second, then one latest-wins', async () => {
    const a = createAnnouncer({ minGapMs: 2000 });
    await vi.advanceTimersByTimeAsync(0);
    const seen = watch(region('status'));
    for (let i = 0; i < 50; i++) {
      a.announce('line', `line ${i}`);
      await vi.advanceTimersByTimeAsync(20);
    }
    expect(seen).toEqual(['line 0']);
    await vi.advanceTimersByTimeAsync(2000);
    expect(seen).toEqual(['line 0', 'line 49']);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(seen).toEqual(['line 0', 'line 49']);
  });

  it('never announces twice within the gap, however the events are spread', async () => {
    const a = createAnnouncer({ minGapMs: 2000 });
    const times: number[] = [];
    const observer = new MutationObserver(() => times.push(Date.now()));
    observer.observe(region('status'), { childList: true, characterData: true, subtree: true });
    for (let i = 0; i < 60; i++) {
      a.announce('line', `line ${i}`);
      await vi.advanceTimersByTimeAsync(700);
    }
    await vi.advanceTimersByTimeAsync(5000);
    expect(times.length).toBeGreaterThan(3);
    for (let i = 1; i < times.length; i++) {
      expect((times[i] as number) - (times[i - 1] as number)).toBeGreaterThanOrEqual(2000);
    }
  });

  it('coalesces by category: the latest text of each pending category goes out together', async () => {
    const a = createAnnouncer({ minGapMs: 2000 });
    a.announce('line', 'first');
    await vi.advanceTimersByTimeAsync(0);
    a.announce('status', 'Reconnecting');
    a.announce('line', 'second');
    a.announce('status', 'Reconnected');
    a.announce('line', 'third');
    await vi.advanceTimersByTimeAsync(2000);
    expect(region('status').textContent).toBe('Reconnected. third');
  });

  it('holds a category to its own, longer gap', async () => {
    const a = createAnnouncer({ minGapMs: 2000, categoryGapMs: { status: 5000 } });
    a.announce('status', 'Connected');
    await vi.advanceTimersByTimeAsync(0);
    a.announce('status', 'Reconnecting');
    await vi.advanceTimersByTimeAsync(4900);
    expect(region('status').textContent).toBe('Connected');
    await vi.advanceTimersByTimeAsync(200);
    expect(region('status').textContent).toBe('Reconnecting');
  });

  it('re-announces identical text after the gap', async () => {
    const a = createAnnouncer({ minGapMs: 1000 });
    a.announce('status', 'Paused');
    await vi.advanceTimersByTimeAsync(1500);
    const seen = watch(region('status'));
    a.announce('status', 'Paused');
    await vi.advanceTimersByTimeAsync(0);
    expect(seen).toHaveLength(1);
    expect(region('status').textContent).toBe('Paused\u00a0');
  });

  it('alert goes to its own assertive-by-role region, unthrottled', async () => {
    const a = createAnnouncer({ minGapMs: 5000 });
    a.announce('status', 'Recording');
    a.alert('Session ended: microphone lost');
    await vi.advanceTimersByTimeAsync(0);
    expect(region('alert').textContent).toBe('Session ended: microphone lost');
    expect(region('status').textContent).toBe('Recording');
  });

  it('destroy removes the regions and cancels pending announcements', async () => {
    const a = createAnnouncer({ minGapMs: 2000 });
    a.announce('line', 'one');
    a.announce('line', 'two');
    a.destroy();
    expect(document.querySelector('[role="status"]')).toBeNull();
    expect(document.querySelector('[role="alert"]')).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('ignores empty text', async () => {
    const a = createAnnouncer({ minGapMs: 2000 });
    const seen = watch(region('status'));
    a.announce('line', '   ');
    await vi.advanceTimersByTimeAsync(5000);
    expect(seen).toEqual([]);
  });
});
