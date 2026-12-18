/**
 * Every engine id the resolver can emit (`services/pipeline_plan.py`) either has a sentence of its
 * own in `PIPELINE_ENGINE_KEYS` or is one of the ids that print the provider's name; and no key
 * names an id the backend never emits (`native` / `pyannote` were such labels once: the local
 * speaker engine reports its provider as `ot-engine`).
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it, expect } from 'vitest';
import en from '$lib/i18n/locales/en.json';
import { PIPELINE_ENGINE_KEYS } from './pipelineKeys';

const PLAN = readFileSync(
  resolve(__dirname, '../../../../backend/app/services/transcription/pipeline_plan.py'),
  'utf8'
);

function literalIds(source: string): string[] {
  return [...source.matchAll(/"([a-z_]+)"/g)].map((m) => m[1] as string);
}

function emittedIds(): string[] {
  const alias = (name: string) => {
    const match = PLAN.match(new RegExp(`${name} = Literal\\[([^\\]]+)\\]`));
    if (!match) throw new Error(`${name} not found in pipeline_plan.py`);
    return literalIds(match[1] as string);
  };
  const speakerId = PLAN.match(/execution: Literal\[("inline_native"[^\]]+)\]/);
  if (!speakerId) throw new Error('speaker_id execution literal not found');
  return [
    ...alias('TranscriptionEngine'),
    ...alias('DiarizationEngine'),
    ...literalIds(speakerId[1] as string),
  ];
}

/** Ids whose step prints the provider's own name (or nothing: the step is off). */
const PRINTS_PROVIDER = new Set(['cloud', 'pyannote_ai', 'asr_config', 'off', 'none']);

describe('pipeline engine ids', () => {
  it('reads the ids the backend emits', () => {
    expect(emittedIds()).toContain('inline_native');
    expect(emittedIds()).toContain('local_gpu');
  });

  it('gives every emitted id a sentence or marks it as printing the provider name', () => {
    const keys = new Set(Object.keys(PIPELINE_ENGINE_KEYS));
    const missing = emittedIds().filter((id) => !keys.has(id) && !PRINTS_PROVIDER.has(id));
    expect(missing).toEqual([]);
  });

  it('has no key for an id the backend never emits', () => {
    const emitted = new Set(emittedIds());
    expect(Object.keys(PIPELINE_ENGINE_KEYS).filter((id) => !emitted.has(id))).toEqual([]);
  });

  it('resolves every key in English', () => {
    const EN = en as Record<string, string>;
    expect(Object.values(PIPELINE_ENGINE_KEYS).filter((k) => !(k in EN))).toEqual([]);
  });
});
