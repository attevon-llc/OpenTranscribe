/**
 * The stage waterfall (#1171): rows come from the server's records, queue wait is a separate
 * row from run time, retries and failures are named in text (not colour alone), and the table
 * is the accessible form.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/svelte';
import type { StageRecord } from '$lib/api/stageTimings';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());
const { fetchStageTimings } = vi.hoisted(() => ({ fetchStageTimings: vi.fn() }));
vi.mock('$lib/api/stageTimings', () => ({ fetchStageTimings }));

import StageWaterfall from './StageWaterfall.svelte';
import { buildWaterfall, formatStageMs } from '$lib/fileDetail/stageWaterfall';

function rec(
  stage: string,
  offsetS: number,
  ms: number,
  extra: Partial<StageRecord> = {}
): StageRecord {
  return {
    uuid: `${stage}-${offsetS}`,
    task_id: 't',
    stage,
    source: 'python',
    started_at: new Date(Date.UTC(2026, 11, 6, 12, 0, offsetS)).toISOString(),
    duration_ms: ms,
    outcome: 'success',
    device: null,
    audio_seconds: null,
    rtf: null,
    ...extra,
  };
}

describe('buildWaterfall', () => {
  it('offsets from the earliest start, numbers retries, flags failures and the queue wait', () => {
    const { rows, totalMs } = buildWaterfall([
      rec('queue', 0, 5000, { source: 'engine' }),
      rec('asr', 5, 4000),
      rec('asr', 10, 1000, { outcome: 'failure' }),
    ]);
    expect(totalMs).toBe(11000);
    expect(rows.map((r) => [r.stage, r.attempt, r.failed, r.isQueueWait])).toEqual([
      ['queue', 1, false, true],
      ['asr', 1, false, false],
      ['asr', 2, true, false],
    ]);
    expect(rows[1]?.startOffsetMs).toBe(5000);
    expect(rows[1]?.leftPct).toBeCloseTo(45.45, 1);
  });

  it('formats milliseconds, seconds and minutes', () => {
    expect([formatStageMs(850), formatStageMs(12340), formatStageMs(185000)]).toEqual([
      '850 ms',
      '12.3 s',
      '3m 5s',
    ]);
  });
});

describe('StageWaterfall', () => {
  beforeEach(() => {
    fetchStageTimings.mockReset();
  });

  it('renders a table row per record with queue wait labelled apart from run time', async () => {
    fetchStageTimings.mockResolvedValue([
      rec('queue', 0, 5000, { source: 'engine' }),
      rec('asr', 5, 4000, { device: 'gpu' }),
      rec('asr', 10, 1000, { outcome: 'failure' }),
    ]);
    const { container } = render(StageWaterfall, { fileUuid: 'f-1' });

    await waitFor(() => expect(container.querySelector('table')).not.toBeNull());
    expect(fetchStageTimings).toHaveBeenCalledWith('f-1');
    const queue = container.querySelector('[data-stage="queue"]')!;
    expect(queue.textContent).toContain('Queue wait');
    expect(queue.textContent).toContain('waiting');
    const asr = container.querySelectorAll('[data-stage="asr"]');
    expect(asr[0]?.textContent).toContain('running');
    expect(asr[0]?.textContent).toContain('GPU');
    expect(asr[1]?.textContent).toContain('Failed');
    expect(asr[1]?.textContent).toContain('Attempt 2');
    expect(container.querySelectorAll('.bar-cell[aria-hidden="true"]').length).toBe(3);
  });

  it('says so when a file has no records', async () => {
    fetchStageTimings.mockResolvedValue([]);
    render(StageWaterfall, { fileUuid: 'f-1' });
    expect(await screen.findByText('No stage timings were recorded for this file.')).toBeTruthy();
  });

  it('reports a failed load as an alert', async () => {
    fetchStageTimings.mockRejectedValue(new Error('boom'));
    const { container } = render(StageWaterfall, { fileUuid: 'f-1' });
    await waitFor(() => expect(container.querySelector('[role="alert"]')).not.toBeNull());
    expect(container.querySelector('[role="alert"]')?.textContent).toContain('Could not load');
  });
});
