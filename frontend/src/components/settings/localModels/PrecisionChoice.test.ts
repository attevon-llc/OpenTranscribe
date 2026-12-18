import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyColonVarsLocale()
);

import PrecisionChoice from './PrecisionChoice.svelte';
import type { LocalModelEntry } from '$lib/api/localModels';

const TRADE = {
  wer_delta_pp: 0.18,
  worst_file_wer_delta_pp: 0.64,
  speed_change_pct: 12,
  vram_change_mib: -450,
  dataset: 'AMI dev, 18 meetings',
  measured_on: '2026-12-08',
  hardware: 'NVIDIA RTX 3080 Ti',
};

function entry(overrides: Partial<LocalModelEntry> = {}): LocalModelEntry {
  return {
    id: 'large-v3-turbo',
    display_name: 'Large V3 Turbo',
    installed: true,
    precision: 'fp16',
    precision_pending: false,
    precisions: [
      { precision: 'fp16', is_default: true, trade: null },
      { precision: 'int8', is_default: false, trade: TRADE },
    ],
    ...overrides,
  } as LocalModelEntry;
}

async function pick(value: string) {
  const select = screen.getByTestId('precision-select-large-v3-turbo') as HTMLSelectElement;
  select.value = value;
  await fireEvent.change(select);
}

describe('PrecisionChoice', () => {
  it('renders nothing for a model with no precision to show, or not installed', () => {
    render(PrecisionChoice, { props: { entry: entry({ precisions: [] }) } });
    expect(screen.queryByTestId('precision-large-v3-turbo')).toBeNull();
    render(PrecisionChoice, { props: { entry: entry({ installed: false }) } });
    expect(screen.queryByTestId('precision-large-v3-turbo')).toBeNull();
  });

  it('lists the engine precisions and shows the one served', () => {
    render(PrecisionChoice, { props: { entry: entry() } });
    const select = screen.getByTestId('precision-select-large-v3-turbo') as HTMLSelectElement;
    expect([...select.options].map((o) => o.value)).toEqual(['fp16', 'int8']);
    expect(select.value).toBe('fp16');
  });

  it('a single precision (the CPU lane) is a fact, not a choice', () => {
    const cpu = entry({
      precision: 'fp32',
      precisions: [{ precision: 'fp32', is_default: true, trade: null }],
    });
    render(PrecisionChoice, { props: { entry: cpu } });
    expect(screen.queryByTestId('precision-select-large-v3-turbo')).toBeNull();
    expect(screen.getByText(/settings\.localModels\.precision\.fp32/)).toBeTruthy();
  });

  it('shows the measured trade before INT8 is chosen, and chooses only on confirm', async () => {
    const choose = vi.fn();
    render(PrecisionChoice, {
      props: { entry: entry() },
      events: { choose: (e: CustomEvent<string>) => choose(e.detail) },
    });
    await pick('int8');
    const disclosure = screen.getByTestId('precision-disclosure');
    expect(disclosure.textContent).toContain('+0.18');
    expect(disclosure.textContent).toContain('+0.64');
    expect(disclosure.textContent).toContain('+12');
    expect(disclosure.textContent).toContain('-450');
    expect(disclosure.textContent).toContain('Dec 8, 2026');
    expect(disclosure.textContent).not.toContain('2026-12-08');
    expect(choose).not.toHaveBeenCalled();
    await fireEvent.click(screen.getByTestId('precision-confirm'));
    expect(choose).toHaveBeenCalledWith('int8');
  });

  it('says "not measured" for a variant with no measurement, never a number', async () => {
    const unmeasured = entry({
      precisions: [
        { precision: 'fp16', is_default: true, trade: null },
        { precision: 'int8', is_default: false, trade: null },
      ],
    });
    render(PrecisionChoice, { props: { entry: unmeasured } });
    await pick('int8');
    expect(screen.getByTestId('precision-not-measured')).toBeTruthy();
    expect(screen.getByTestId('precision-disclosure').textContent).not.toMatch(/\d+\.\d/);
  });

  it('cancelling the disclosure chooses nothing and keeps the served precision', async () => {
    const choose = vi.fn();
    render(PrecisionChoice, { props: { entry: entry() }, events: { choose } });
    await pick('int8');
    await fireEvent.click(screen.getByTestId('precision-cancel'));
    expect(choose).not.toHaveBeenCalled();
    const select = screen.getByTestId('precision-select-large-v3-turbo') as HTMLSelectElement;
    expect(select.value).toBe('fp16');
  });

  it('says when the choice waits for the next start', () => {
    render(PrecisionChoice, {
      props: { entry: entry({ precision: 'int8', precision_pending: true }) },
    });
    expect(screen.getByTestId('precision-pending-large-v3-turbo')).toBeTruthy();
  });

  it('uses the settings tokens and the shared select, with no hand-sized control', async () => {
    const source = (await import('./PrecisionChoice.svelte?raw')).default as string;
    const css = source.slice(source.indexOf('<style>'));
    expect(css).not.toMatch(/--font-size-/);
    expect(css).not.toMatch(/(^|\n)\s*select\s*\{/);
  });
});
