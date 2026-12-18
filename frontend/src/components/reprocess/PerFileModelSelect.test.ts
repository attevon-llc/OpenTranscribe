/**
 * The model choice of an upload or reprocess names what each option returns (#1243): flags in
 * the native option text, the selected option's badges and what they mean under the select.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, waitFor } from '@testing-library/svelte';

const asrApi = vi.hoisted(() => ({ getProviders: vi.fn(), getStatus: vi.fn() }));
vi.mock('$lib/api/asrSettings', () => ({ ASRSettingsApi: asrApi }));
vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyWithVarsLocale()
);

import PerFileModelSelect from './PerFileModelSelect.svelte';

const provider = (id: string, extra: Record<string, unknown> = {}) => ({
  provider: id,
  id,
  display_name: id === 'local' ? 'Local (GPU)' : 'Gladia',
  name: id,
  supports_diarization: true,
  timestamp_granularity: 'word',
  status: 'tested',
  models: [],
  ...extra,
});

beforeEach(() => {
  vi.clearAllMocks();
  // The Fast model is listed only while the server offers it and it is downloaded.
  const fast = { id: 'base', name: 'b', display_name: 'Base', downloaded: true };
  asrApi.getProviders.mockResolvedValue({
    providers: [
      provider('local', { models: [fast] }),
      provider('gladia', { supports_diarization: false }),
    ],
  });
});

const options = (c: HTMLElement) =>
  Array.from(c.querySelectorAll('option')).map((o) => o.textContent ?? '');
const noteKeys = (c: HTMLElement) =>
  Array.from(c.querySelectorAll('[data-testid="capability-note"]')).map((n) =>
    n.getAttribute('data-key')
  );

describe('PerFileModelSelect', () => {
  it('puts speakers and timing in every native option and explains the selected one', async () => {
    asrApi.getStatus.mockResolvedValue({ deployment_mode: 'full', is_cloud_provider: false });
    const { container } = render(PerFileModelSelect, { props: { adminModel: 'large-v3-turbo' } });
    await waitFor(() => expect(noteKeys(container)).toHaveLength(1));
    expect(options(container)).toHaveLength(2);
    for (const text of options(container)) {
      expect(text).not.toContain('settings.asrProvider');
    }
    const select = container.querySelector('select') as HTMLSelectElement;
    const hint = container.querySelector('[data-testid="per-file-model-flags"]') as HTMLElement;
    expect(select.getAttribute('aria-describedby')).toBe(hint.id);
    expect(noteKeys(container)).toEqual(['settings.asrProvider.implication.speakersLocal']);
  });

  it('names the saved cloud provider for "my setting" and warns when it is text only', async () => {
    asrApi.getStatus.mockResolvedValue({
      deployment_mode: 'full',
      is_cloud_provider: true,
      active_provider: 'gladia',
      active_model: 'solaria-1',
    });
    const { container } = render(PerFileModelSelect, { props: { adminModel: 'large-v3-turbo' } });
    await waitFor(() => expect(options(container)[0]).toContain('uploader.cloudDefaultOption'));
    expect(options(container)[0]).toContain('Gladia');
    expect(options(container)[0]).not.toContain('settings.asrProvider');
    expect(noteKeys(container)).toEqual(['settings.asrProvider.implication.textOnly']);
  });

  it('offers only the provider on lite and drops a stored Fast choice', async () => {
    asrApi.getStatus.mockResolvedValue({
      deployment_mode: 'lite',
      is_cloud_provider: true,
      active_provider: 'gladia',
      active_model: 'solaria-1',
    });
    const { container } = render(PerFileModelSelect, { props: { value: 'base' } });
    await waitFor(() => expect(options(container)).toHaveLength(1));
    expect(noteKeys(container)).toEqual(['settings.asrProvider.implication.textOnlyLite']);
    expect((container.querySelector('select') as HTMLSelectElement).selectedIndex).toBe(0);
  });

  it('offers only "my setting", without flags, when the catalog cannot be read', async () => {
    asrApi.getProviders.mockRejectedValue(new Error('down'));
    asrApi.getStatus.mockRejectedValue(new Error('down'));
    const { container } = render(PerFileModelSelect, {});
    await waitFor(() => expect(asrApi.getProviders).toHaveBeenCalled());
    expect(options(container)).toEqual(['uploader.highQualityOption{"model":"large-v3-turbo"}']);
    expect(container.querySelector('[data-testid="per-file-model-flags"]')).toBeNull();
  });

  it('lists the downloaded local models in family groups where the engine is active', async () => {
    asrApi.getProviders.mockResolvedValue({
      providers: [
        provider('local', {
          models: [
            { id: 'small', name: 's', display_name: 'Small', downloaded: true, family: 'whisper' },
            {
              id: 'parakeet-tdt-0.6b-v3',
              name: 'p',
              display_name: 'Parakeet TDT 0.6B v3',
              downloaded: true,
              family: 'parakeet',
            },
            {
              id: 'large-v3',
              name: 'l',
              display_name: 'Large V3',
              downloaded: false,
              family: 'whisper',
            },
          ],
        }),
      ],
    });
    asrApi.getStatus.mockResolvedValue({
      deployment_mode: 'full',
      is_cloud_provider: false,
      engine_backend_active: true,
    });
    const { container } = render(PerFileModelSelect, { props: { adminModel: 'large-v3-turbo' } });
    await waitFor(() => expect(container.querySelectorAll('optgroup')).toHaveLength(2));
    const groups = Array.from(container.querySelectorAll('optgroup')).map((g) => [
      g.getAttribute('label'),
      Array.from(g.querySelectorAll('option')).map((o) => o.textContent),
    ]);
    expect(groups).toEqual([
      ['settings.localModels.family.whisper', ['Small']],
      ['settings.localModels.family.parakeet', ['Parakeet TDT 0.6B v3']],
    ]);
  });

  it('adds no groups on the Python path', async () => {
    asrApi.getStatus.mockResolvedValue({ deployment_mode: 'full', is_cloud_provider: false });
    const { container } = render(PerFileModelSelect, { props: { adminModel: 'large-v3-turbo' } });
    await waitFor(() => expect(options(container)).toHaveLength(2));
    expect(container.querySelectorAll('optgroup')).toHaveLength(0);
  });
});
