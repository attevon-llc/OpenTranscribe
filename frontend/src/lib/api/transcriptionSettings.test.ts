import { describe, it, expect, vi, beforeEach } from 'vitest';

/**
 * `groupLanguages` is the real logic in this module — a partition + two
 * independent sorts. The CRUD
 * functions get one request-shape assertion each.
 */
const mockInstance = vi.hoisted(() => ({ delete: vi.fn(), get: vi.fn(), put: vi.fn() }));
vi.mock('$lib/axios', async () =>
  (await import('$testMocks/serviceMocks')).axiosModuleWith(mockInstance)
);
import {
  DEFAULT_TRANSCRIPTION_SETTINGS,
  isLightweightModel,
  getTranscriptionSettings,
  getTranscriptionSystemDefaults,
  groupLanguages,
  resetTranscriptionSettings,
  updateTranscriptionSettings,
} from './transcriptionSettings';

beforeEach(() => {
  vi.clearAllMocks();
  mockInstance.get.mockResolvedValue({ data: {} });
  mockInstance.put.mockResolvedValue({ data: {} });
  mockInstance.delete.mockResolvedValue({ data: {} });
});

describe('groupLanguages', () => {
  it('partitions languages into common and other by set membership', () => {
    const all = { en: 'English', fr: 'French', ja: 'Japanese' };
    const { common, other } = groupLanguages(all, ['en', 'fr']);
    expect(common.map((l) => l.code)).toEqual(['en', 'fr']);
    expect(other.map((l) => l.code)).toEqual(['ja']);
  });

  it('treats a language code missing from commonCodes as "other", not a crash', () => {
    const all = { en: 'English', xx: 'Unknownish' };
    const { common, other } = groupLanguages(all, ['en']);
    expect(common.map((l) => l.code)).toEqual(['en']);
    expect(other.map((l) => l.code)).toEqual(['xx']);
  });

  it('puts everything into "other" when commonCodes is empty', () => {
    const all = { en: 'English', fr: 'French' };
    const { common, other } = groupLanguages(all, []);
    expect(common).toEqual([]);
    expect(other.map((l) => l.code).sort()).toEqual(['en', 'fr']);
  });

  it('sorts the common group by position in commonCodes, not input order', () => {
    // Input order is en, fr, ja; commonCodes asks for ja before en before fr.
    const all = { en: 'English', fr: 'French', ja: 'Japanese' };
    const { common } = groupLanguages(all, ['ja', 'en', 'fr']);
    expect(common.map((l) => l.code)).toEqual(['ja', 'en', 'fr']);
  });

  it('sorts the other group alphabetically by name, not by code', () => {
    const all = { zz: 'Albanian', aa: 'Zulu' };
    const { other } = groupLanguages(all, []);
    expect(other.map((l) => l.name)).toEqual(['Albanian', 'Zulu']);
  });
});

describe('CRUD requests', () => {
  it('gets transcription settings from the user-settings endpoint', async () => {
    mockInstance.get.mockResolvedValue({ data: { diarization_source: 'provider' } });
    const result = await getTranscriptionSettings();
    expect(mockInstance.get).toHaveBeenCalledWith('/user-settings/transcription');
    expect(result).toEqual({ diarization_source: 'provider' });
  });

  it('updates transcription settings by putting the partial payload', async () => {
    const patch = { diarization_source: 'local' as const };
    mockInstance.put.mockResolvedValue({ data: { ...patch } });
    const result = await updateTranscriptionSettings(patch);
    expect(mockInstance.put).toHaveBeenCalledWith('/user-settings/transcription', patch);
    expect(result).toEqual(patch);
  });

  it('resets settings via DELETE and returns the reset response', async () => {
    const resetResponse = {
      message: 'reset',
      default_settings: { diarization_source: 'provider' },
    };
    mockInstance.delete.mockResolvedValue({ data: resetResponse });
    const result = await resetTranscriptionSettings();
    expect(mockInstance.delete).toHaveBeenCalledWith('/user-settings/transcription');
    expect(result).toEqual(resetResponse);
  });

  it('scopes a reset to one field group through the group query param', async () => {
    mockInstance.delete.mockResolvedValue({ data: { message: 'reset' } });
    const result = await resetTranscriptionSettings('speakers');
    expect(result).toEqual({ message: 'reset' });
    expect(mockInstance.delete).toHaveBeenCalledWith('/user-settings/transcription', {
      params: { group: 'speakers' },
    });
  });

  it('gets system defaults from the system-defaults endpoint', async () => {
    mockInstance.get.mockResolvedValue({ data: { diarization_source_default: 'provider' } });
    const result = await getTranscriptionSystemDefaults();
    expect(mockInstance.get).toHaveBeenCalledWith('/user-settings/transcription/system-defaults');
    expect(result).toEqual({ diarization_source_default: 'provider' });
  });
});

describe('transcription settings carry no speaker-count fields (SPKN)', () => {
  it('has no speaker range or prompt behaviour in the client defaults', () => {
    expect(Object.keys(DEFAULT_TRANSCRIPTION_SETTINGS).filter((k) => /speaker/i.test(k))).toEqual(
      []
    );
  });
});

describe('isLightweightModel', () => {
  it('recognises the models the server routes to the CPU worker', () => {
    expect(['tiny', 'tiny.en', 'base', 'base.en'].every(isLightweightModel)).toBe(true);
    expect(isLightweightModel('large-v3-turbo')).toBe(false);
    expect(isLightweightModel(null)).toBe(false);
  });
});
