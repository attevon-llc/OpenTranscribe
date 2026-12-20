import { describe, it, expect, vi } from 'vitest';
import { render } from '@testing-library/svelte';

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import SystemStatisticsPanel from './SystemStatisticsPanel.svelte';
import { initialSystemStats, type SystemStats } from '$lib/settings/adminLoaders';

function renderGpus(gpus: unknown[]) {
  const base = initialSystemStats((key: string) => key);
  const stats = { ...base, system: { ...base.system, gpus } } as SystemStats;
  return render(SystemStatisticsPanel, { stats, statsLoading: false });
}

const card = (over: Record<string, unknown> = {}) => ({
  available: true,
  status: 'ok',
  name: 'NVIDIA RTX A6000',
  engine: 'ot-engine-b',
  memory_total: '48 GB',
  memory_used: '12 GB',
  memory_free: '36 GB',
  memory_percent: '25.0%',
  utilization_percent: '37%',
  temperature_celsius: 61,
  ...over,
});

describe('SystemStatisticsPanel GPU card', () => {
  it('names the engine behind the card by its host name', () => {
    const { container } = renderGpus([card()]);
    expect(container.textContent).toContain('NVIDIA RTX A6000 (ot-engine-b)');
  });

  it('labels every value the board does not report, never a zero or a blank', () => {
    const { container } = renderGpus([
      card({
        memory_total: null,
        memory_used: null,
        memory_free: null,
        memory_percent: null,
        utilization_percent: null,
        temperature_celsius: null,
      }),
    ]);
    const text = container.textContent ?? '';
    expect(text.match(/settings\.statistics\.notReported/g)).toHaveLength(6);
    const gpuCard = text.slice(text.indexOf('settings.statistics.gpuVram'));
    expect(gpuCard).not.toMatch(/\d%|°C/);
  });

  it('says the engine is not reporting instead of inventing a card', () => {
    const { container } = renderGpus([{ available: false, status: 'engine_not_reporting' }]);
    expect(container.textContent).toContain('settings.statistics.engineNotReporting');
  });

  it('shows a GPU engine without a sample yet as waiting, not as having no GPU', () => {
    const { container } = renderGpus([
      { available: false, loading: true, status: 'waiting', engine: 'ot-engine' },
    ]);
    const text = container.textContent ?? '';
    expect(text).toContain('settings.statistics.gpuWaitingFirstSample');
    expect(text).not.toContain('settings.statistics.noGpu');
  });
});
