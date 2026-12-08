import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/svelte';

const api = vi.hoisted(() => ({
  getLocalModelCatalog: vi.fn(),
  startLocalModelDownload: vi.fn(),
  cancelLocalModelDownload: vi.fn(),
  acceptModelLicence: vi.fn(),
}));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn() }));

vi.mock('$lib/api/localModels', () => api);
vi.mock('$lib/api/asrSettings', () => ({ ASRSettingsApi: {} }));
vi.mock('$stores/toast', () => ({ toastStore: toast }));
vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).keyColonVarsLocale()
);

import LocalModelLibrary from './LocalModelLibrary.svelte';

const EN = 'nemotron-speech-streaming-en-0_6b';
const MULTI = 'nemotron-3_5-asr-streaming-0_6b';
const VERSION = 'cd'.repeat(32);

const streaming = (id: string, over: Record<string, unknown> = {}) => ({
  id,
  display_name: id === EN ? 'Nemotron Speech Streaming EN 0.6B' : 'Nemotron 3.5 ASR Streaming 0.6B',
  approx_bytes: 2_400_000_000,
  multilingual: id === MULTI,
  language_count: id === MULTI ? 29 : 1,
  licence_id: id === EN ? 'nvidia-open-model-license' : 'openmdw-1.1',
  licence_name: id === EN ? 'NVIDIA Open Model License' : 'OpenMDW-1.1',
  licence_url: 'https://example.com/licence',
  model_card_url: 'https://example.com/card',
  licence_acceptance_required: true,
  licence_accepted: false,
  licence_version: VERSION,
  serving: false,
  ...over,
});

const catalog = (rows: unknown[]) => ({
  models: [],
  streaming_models: rows,
  profile: 'self_hosted',
  download: null,
  free_bytes: 50_000_000_000,
  cache_writable: true,
  active_model: 'large-v3-turbo',
});

beforeEach(() => {
  vi.clearAllMocks();
});

describe('live streaming models in the model library', () => {
  it('lists each model with its licence and offers Review licence until it is accepted', async () => {
    api.getLocalModelCatalog.mockResolvedValue(
      catalog([streaming(EN), streaming(MULTI, { licence_accepted: true, serving: true })])
    );
    render(LocalModelLibrary, { props: { locked: false } });

    const en = await screen.findByTestId(`streaming-model-${EN}`);
    expect(within(en).getByText('NVIDIA Open Model License')).toBeInTheDocument();
    expect(within(en).getByText('settings.localModels.licence.required')).toBeInTheDocument();
    expect(
      within(en).getByRole('button', { name: /settings.localModels.licence.review/ })
    ).toBeInTheDocument();

    const multi = screen.getByTestId(`streaming-model-${MULTI}`);
    expect(within(multi).getByText('OpenMDW-1.1')).toBeInTheDocument();
    expect(
      within(multi).getByText('settings.localModels.streaming.status.serving')
    ).toBeInTheDocument();
    expect(within(multi).queryByRole('button')).toBeNull();
  });

  it('accepts the licence version it showed, then says how to install the model', async () => {
    api.getLocalModelCatalog
      .mockResolvedValueOnce(catalog([streaming(EN)]))
      .mockResolvedValue(catalog([streaming(EN, { licence_accepted: true })]));
    api.acceptModelLicence.mockResolvedValue(undefined);
    render(LocalModelLibrary, { props: { locked: false } });

    const row = await screen.findByTestId(`streaming-model-${EN}`);
    await fireEvent.click(
      within(row).getByRole('button', { name: /settings.localModels.licence.review/ })
    );
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/NVIDIA Open Model License/)).toBeInTheDocument();
    await fireEvent.click(within(dialog).getByTestId('licence-confirm'));
    await fireEvent.click(within(dialog).getByTestId('licence-accept'));

    await waitFor(() => expect(api.acceptModelLicence).toHaveBeenCalledWith(EN, VERSION));
    expect(await screen.findByTestId(`streaming-install-${EN}`)).toHaveTextContent(
      'settings.localModels.streaming.install'
    );
    expect(api.getLocalModelCatalog).toHaveBeenCalledTimes(2);
  });

  it('shows no streaming section when the server lists none', async () => {
    api.getLocalModelCatalog.mockResolvedValue(catalog([]));
    render(LocalModelLibrary, { props: { locked: false } });
    await screen.findByTestId('local-model-profile');
    expect(screen.queryByTestId('streaming-models')).toBeNull();
  });
});
