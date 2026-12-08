import { describe, expect, it } from 'vitest';
import type { LiveEngineInfo } from '$lib/api/live';
import { engineRows, liveLanguages, noEngineForLanguage } from '$lib/live/engineChoices';

const info = (over: Partial<LiveEngineInfo> & Pick<LiveEngineInfo, 'engine'>): LiveEngineInfo => ({
  installed: true,
  licence_accepted: true,
  languages: ['en', 'de'],
  latency_class: 'medium',
  capacity_free: 2,
  ...over,
});

const catalog = [
  info({ engine: 'nvidia_streaming', latency_class: 'low', languages: ['en'] }),
  info({ engine: 'parakeet' }),
  info({ engine: 'whisper', latency_class: 'high', languages: ['en', 'de', 'ja'] }),
];

const row = (rows: ReturnType<typeof engineRows>, choice: string) =>
  rows.find((r) => r.choice === choice);

describe('engineRows', () => {
  it('lists auto first, then the engines in preference order', () => {
    expect(engineRows(catalog, 'en').map((r) => r.choice)).toEqual([
      'auto',
      'nvidia_streaming',
      'parakeet',
      'whisper',
    ]);
  });

  it('disables NVIDIA streaming without a licence acceptance and enables it with one', () => {
    const without = [
      info({ engine: 'nvidia_streaming', licence_accepted: false, languages: ['en'] }),
    ];
    expect(row(engineRows(without, 'en'), 'nvidia_streaming')?.disabled).toBe('licence_needed');
    const accepted = [info({ engine: 'nvidia_streaming', languages: ['en'] })];
    expect(row(engineRows(accepted, 'en'), 'nvidia_streaming')?.disabled).toBeNull();
  });

  it('flags Whisper as the higher-latency engine and nothing else', () => {
    const rows = engineRows(catalog, 'en');
    expect(rows.filter((r) => r.higherLatency).map((r) => r.choice)).toEqual(['whisper']);
  });

  it('disables an engine that is not installed, has no free slot, or lacks the language', () => {
    const rows = engineRows(
      [
        info({ engine: 'nvidia_streaming', installed: false, licence_accepted: false }),
        info({ engine: 'parakeet', capacity_free: 0 }),
        info({ engine: 'whisper', languages: ['en'] }),
      ],
      'de'
    );
    expect(rows.map((r) => r.disabled)).toEqual([
      'not_installed', // auto: nothing usable
      'not_installed',
      'no_slot',
      'language',
    ]);
  });

  it('lets only Whisper take "Detect automatically": the engine refuses any other by name', () => {
    const rows = engineRows(catalog, 'auto');
    expect(rows.map((r) => [r.choice, r.disabled])).toEqual([
      ['auto', null],
      ['nvidia_streaming', 'language'],
      ['parakeet', 'language'],
      ['whisper', null],
    ]);
  });

  it('keeps auto enabled while any engine can serve the language', () => {
    expect(row(engineRows(catalog, 'ja'), 'auto')?.disabled).toBeNull();
  });
});

describe('noEngineForLanguage', () => {
  it('is false when one engine covers the language and true when none does', () => {
    expect(noEngineForLanguage(catalog, 'ja')).toBe(false);
    expect(noEngineForLanguage(catalog, 'xx')).toBe(true);
    expect(noEngineForLanguage([], 'auto')).toBe(true);
  });
});

describe('liveLanguages', () => {
  it('is the sorted union over usable engines only', () => {
    const engines = [
      info({ engine: 'parakeet', languages: ['de', 'en'] }),
      info({ engine: 'whisper', languages: ['ja'], installed: false }),
    ];
    expect(liveLanguages(engines)).toEqual(['de', 'en']);
  });
});
