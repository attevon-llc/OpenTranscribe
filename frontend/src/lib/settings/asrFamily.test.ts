import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { ASR_FAMILY_OPTIONS, pickerState } from './asrFamily';

describe('the ASR engine picker options', () => {
  it('lists Auto, Parakeet and Whisper, in that order', () => {
    expect(ASR_FAMILY_OPTIONS.map((o) => o.id)).toEqual(['auto', 'parakeet', 'whisper']);
  });

  it('has a translated label and one-line trade-off for each option', () => {
    const en = JSON.parse(
      readFileSync(resolve(__dirname, '../i18n/locales/en.json'), 'utf8')
    ) as Record<string, string>;
    for (const option of ASR_FAMILY_OPTIONS) {
      expect(en[option.labelKey]?.length, option.labelKey).toBeGreaterThan(3);
      expect(en[option.hintKey]?.length, option.hintKey).toBeGreaterThan(20);
    }
  });
});

describe('pickerState', () => {
  it('is disabled, without a note, while the settings load', () => {
    expect(pickerState(null, false)).toEqual({ disabled: true, showInactiveNote: false });
  });

  it('is disabled with the explanation when the engine backend is not active', () => {
    expect(pickerState({ engine_backend_active: false }, false)).toEqual({
      disabled: true,
      showInactiveNote: true,
    });
  });

  it('is usable when the engine backend is active', () => {
    expect(pickerState({ engine_backend_active: true }, false)).toEqual({
      disabled: false,
      showInactiveNote: false,
    });
  });

  it('is disabled while a choice is being saved', () => {
    expect(pickerState({ engine_backend_active: true }, true).disabled).toBe(true);
  });
});
