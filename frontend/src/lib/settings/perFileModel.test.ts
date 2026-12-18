import { describe, it, expect, vi } from 'vitest';
import type { ASRProviderInfo } from '$lib/api/asrSettings';

vi.mock('$lib/api/asrSettings', () => ({ ASRSettingsApi: {} }));

import { FAST_MODEL, optionName, perFileOptions, type PerFileFacts } from './perFileModel';
import { defined } from '$testMocks/defined';

function provider(id: string, overrides: Partial<ASRProviderInfo> = {}): ASRProviderInfo {
  return {
    provider: id as ASRProviderInfo['provider'],
    id,
    display_name: id === 'local' ? 'Local (GPU)' : defined(id[0]).toUpperCase() + id.slice(1),
    name: id,
    description: '',
    requires_api_key: false,
    supports_region: false,
    supports_base_url: false,
    supports_diarization: true,
    supports_vocabulary: false,
    supports_translation: false,
    sdk_available: true,
    status: 'tested',
    status_note: '',
    diarization_quality: '',
    timestamp_granularity: 'word',
    models: [],
    ...overrides,
  };
}

const PROVIDERS = [
  provider('local', {
    models: [
      { id: 'large-v3-turbo', name: 'large-v3-turbo', display_name: 'Large V3 Turbo' },
      { id: 'base', name: 'base', display_name: 'Base', downloaded: true },
    ],
  }),
  provider('openai', {
    supports_diarization: false,
    timestamp_granularity: 'none',
    models: [
      {
        id: 'whisper-1',
        name: 'whisper-1',
        display_name: 'whisper-1',
        timestamp_granularity: 'segment',
      },
    ],
  }),
];

function facts(
  status: Partial<PerFileFacts['status']>,
  providers = PROVIDERS,
  engineActive = false
): PerFileFacts {
  return {
    providers,
    status: { ...status, engine_backend_active: engineActive } as PerFileFacts['status'],
  };
}

/** The first option offered for these facts. */
const firstOption = (status: Partial<PerFileFacts['status']>) =>
  defined(perFileOptions(facts(status), 'large-v3-turbo')[0]);
const fullOptions = () => perFileOptions(facts({ deployment_mode: 'full' }), 'large-v3-turbo');

describe('the per-file model options and what each returns (#1243)', () => {
  it('names this server model when nothing else transcribes, with the catalog local flags', () => {
    const def = defined(fullOptions()[0]);
    const fast = defined(fullOptions()[1]);
    expect(def).toMatchObject({ value: null, kind: 'default', local: true, vendor: null });
    expect(def.capability).toMatchObject({ returnsSpeakers: true, timing: 'word' });
    expect(fast).toMatchObject({ value: FAST_MODEL, kind: 'fast', local: true });
    expect(fast.capability).toMatchObject({ returnsSpeakers: true, timing: 'word' });
  });

  it('names the saved cloud provider as what "my setting" runs, with its own flags', () => {
    const def = firstOption({
      deployment_mode: 'full',
      is_cloud_provider: true,
      active_provider: 'openai',
      active_model: 'whisper-1',
    });
    expect(def).toMatchObject({ local: false, vendor: 'Openai', model: 'whisper-1' });
    expect(def.capability).toMatchObject({ returnsSpeakers: false, timing: 'segment' });
  });

  it('offers no Fast option on lite, which cannot transcribe on this server', () => {
    const options = perFileOptions(
      facts({
        deployment_mode: 'lite',
        is_cloud_provider: true,
        active_provider: 'openai',
        active_model: 'whisper-1',
      }),
      'large-v3-turbo'
    );
    expect(options.map((o) => o.kind)).toEqual(['default']);
  });

  it('leaves the Fast option out while its model is not downloaded', () => {
    const notDownloaded = [
      provider('local', {
        models: [
          { id: 'large-v3-turbo', name: 'a', display_name: 'Large V3 Turbo', downloaded: true },
          { id: FAST_MODEL, name: 'b', display_name: 'Base', downloaded: false },
        ],
      }),
    ];
    const options = perFileOptions(
      facts({ deployment_mode: 'full' }, notDownloaded),
      'large-v3-turbo'
    );
    expect(options.map((o) => o.kind)).toEqual(['default']);
  });

  it('leaves the Fast option out when the catalog does not offer its model', () => {
    // The engine does not serve it, so the server lists only the models it can run.
    const servedOnly = [
      provider('local', {
        models: [
          { id: 'large-v3-turbo', name: 'a', display_name: 'Large V3 Turbo', downloaded: true },
        ],
      }),
    ];
    const options = perFileOptions(
      facts({ deployment_mode: 'full' }, servedOnly),
      'large-v3-turbo'
    );
    expect(options.map((o) => o.kind)).toEqual(['default']);
  });

  it('claims no flags, and offers no Fast option, when the catalog could not be read', () => {
    const options = perFileOptions(null, 'large-v3-turbo');
    expect(options.map((o) => o.capability)).toEqual([null]);
  });

  it('writes each option name as one translated string', () => {
    const t = (key: string, vars?: Record<string, string>) =>
      vars ? `${key}|${Object.values(vars).join('|')}` : key;
    const def = defined(fullOptions()[0]);
    const fast = defined(fullOptions()[1]);
    expect(optionName(def, t)).toBe('uploader.highQualityOption|large-v3-turbo');
    expect(optionName(fast, t)).toBe('uploader.fastProcessingOption');
    const cloud = firstOption({
      is_cloud_provider: true,
      active_provider: 'openai',
      active_model: 'whisper-1',
    });
    expect(optionName(cloud, t)).toBe('uploader.cloudDefaultOption|Openai|whisper-1');
  });

  describe('on the engine path (#366)', () => {
    const ENGINE_PROVIDERS = [
      provider('local', {
        models: [
          {
            id: 'large-v3-turbo',
            name: 'a',
            display_name: 'Large V3 Turbo',
            downloaded: true,
            family: 'whisper',
          },
          { id: 'base', name: 'b', display_name: 'Base', downloaded: true, family: 'whisper' },
          {
            id: 'large-v3',
            name: 'c',
            display_name: 'Large V3',
            downloaded: false,
            family: 'whisper',
          },
          { id: 'small', name: 'd', display_name: 'Small', downloaded: true, family: 'whisper' },
          {
            id: 'parakeet-tdt-0.6b-v3',
            name: 'e',
            display_name: 'Parakeet TDT 0.6B v3',
            downloaded: true,
            family: 'parakeet',
          },
        ],
      }),
    ];

    it('offers every downloaded local model after the default and Fast, grouped by family', () => {
      const options = perFileOptions(
        facts({ deployment_mode: 'full' }, ENGINE_PROVIDERS, true),
        'large-v3-turbo'
      );
      expect(options.map((o) => o.value)).toEqual([null, 'base', 'small', 'parakeet-tdt-0.6b-v3']);
      expect(options.map((o) => o.family)).toEqual([null, null, 'whisper', 'parakeet']);
      expect(options.find((o) => o.family === 'parakeet')).toMatchObject({
        kind: 'local',
        local: true,
        model: 'Parakeet TDT 0.6B v3',
      });
    });

    it('does not offer models that are not downloaded, or the model "my setting" already runs', () => {
      const values = perFileOptions(
        facts({ deployment_mode: 'full' }, ENGINE_PROVIDERS, true),
        'large-v3-turbo'
      ).map((o) => o.value);
      expect(values).not.toContain('large-v3');
      expect(values).not.toContain('large-v3-turbo');
    });

    it('keeps the Python-path list when the engine is not active', () => {
      const options = perFileOptions(
        facts({ deployment_mode: 'full' }, ENGINE_PROVIDERS, false),
        'large-v3-turbo'
      );
      expect(options.map((o) => o.value)).toEqual([null, 'base']);
    });

    it('names a local model by its catalog display name', () => {
      const parakeet = perFileOptions(
        facts({ deployment_mode: 'full' }, ENGINE_PROVIDERS, true),
        'large-v3-turbo'
      ).find((o) => o.family === 'parakeet');
      expect(parakeet && optionName(parakeet, (key) => key)).toBe('Parakeet TDT 0.6B v3');
    });
  });
});
