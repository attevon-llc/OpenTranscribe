import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

vi.mock('$lib/api/privacy', async (importOriginal) => {
  const actual = await importOriginal<typeof import('$lib/api/privacy')>();
  return { ...actual, PrivacyApi: { getPurgeStatus: vi.fn() } };
});

import { PrivacyApi, type PurgeStatus } from '$lib/api/privacy';
import { followPurge } from './purgeFollow';

const read = vi.mocked(PrivacyApi.getPurgeStatus);
const status = (s: PurgeStatus['status']): PurgeStatus => ({
  task_id: 't',
  status: s,
  counts: null,
  residual: null,
  residual_ok: null,
  residual_unverified: [],
  audit: [],
});

beforeEach(() => {
  vi.useFakeTimers();
  read.mockReset();
  vi.spyOn(console, 'error').mockImplementation(() => {});
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('followPurge', () => {
  it('reports every read and stops at the first terminal state', async () => {
    read
      .mockResolvedValueOnce(status('pending'))
      .mockResolvedValueOnce(status('in_progress'))
      .mockResolvedValueOnce(status('completed'));
    const seen: string[] = [];
    followPurge('t', (s) => seen.push(s.status), { pollMs: 10 });
    await vi.advanceTimersByTimeAsync(100);
    expect(seen).toEqual(['pending', 'in_progress', 'completed']);
    expect(read).toHaveBeenCalledTimes(3);
  });

  it('retries a failed read instead of reporting it as a state', async () => {
    read.mockRejectedValueOnce(new Error('net')).mockResolvedValueOnce(status('completed'));
    const seen: string[] = [];
    followPurge('t', (s) => seen.push(s.status), { pollMs: 10 });
    await vi.advanceTimersByTimeAsync(50);
    expect(seen).toEqual(['completed']);
  });

  it('gives up when the time budget ends and stops on demand', async () => {
    read.mockResolvedValue(status('in_progress'));
    const onGiveUp = vi.fn();
    followPurge('t', () => {}, { pollMs: 10, maxMs: 25, onGiveUp });
    await vi.advanceTimersByTimeAsync(200);
    expect(onGiveUp).toHaveBeenCalledOnce();

    read.mockClear();
    const stop = followPurge('t', () => {}, { pollMs: 10 });
    await vi.advanceTimersByTimeAsync(0);
    stop();
    const calls = read.mock.calls.length;
    await vi.advanceTimersByTimeAsync(100);
    expect(read.mock.calls.length).toBe(calls);
  });
});
