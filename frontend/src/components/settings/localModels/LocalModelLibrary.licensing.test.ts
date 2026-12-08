import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent, within } from '@testing-library/svelte';

vi.mock('$lib/api/localModels');
vi.mock('$lib/api/asrSettings', () => ({ ASRSettingsApi: {} }));
vi.mock('$stores/toast', async () => (await import('$testMocks/toastMocks')).toastStoreMock());
vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).keyColonVarsLocale()
);

import LocalModelLibrary from './LocalModelLibrary.svelte';
import * as localModelsModule from '$lib/api/localModels';
import { looseApiMock } from '$testMocks/apiModuleMocks';
import { toastStore } from '$stores/toast';

const api = looseApiMock(localModelsModule);
const toast = vi.mocked(toastStore);

beforeEach(() => {
  vi.clearAllMocks();
});

const LICENCE_VERSION = 'ab'.repeat(32);
const model = (over: Record<string, unknown> = {}) => ({
  id: 'streaming',
  display_name: 'Streaming',
  repo_id: 'nvidia/streaming',
  approx_bytes: 2_000_000_000,
  vram_hint_gb: 4,
  language_support: 'english_only',
  supports_translation: false,
  is_default: false,
  family: 'parakeet',
  language_count: 1,
  timestamp_grid_ms: 80,
  licence_id: 'NVIDIA-OML',
  licence_url: 'https://example.com/licence',
  commercial_use: true,
  restricted: false,
  recommended_for: [],
  licence_acceptance_required: true,
  licence_accepted: false,
  licence_version: LICENCE_VERSION,
  installed: false,
  served: false,
  install: null,
  is_active: false,
  ...over,
});
const modelCatalog = (m = model()) => ({
  models: [m],
  engine_reachable: true,
  installing: null,
  active_model: 'small',
});

async function openDialog() {
  render(LocalModelLibrary, { props: { locked: false } });
  const row = await screen.findByTestId('local-model-streaming');
  await fireEvent.click(
    within(row).getByRole('button', { name: /settings.localModels.licence.review/ })
  );
}

describe('model licence acceptance', () => {
  beforeEach(() => {
    api.getLocalModelCatalog.mockResolvedValue(modelCatalog());
  });

  it('offers Review licence instead of Install until the licence is accepted', async () => {
    render(LocalModelLibrary, { props: { locked: false } });
    const row = await screen.findByTestId('local-model-streaming');
    expect(within(row).queryByRole('button', { name: /settings.localModels.install/ })).toBeNull();
    expect(
      within(row).getByRole('button', { name: /settings.localModels.licence.review/ })
    ).toBeInTheDocument();
  });

  it('cannot accept before the box is ticked, then sends the version it showed', async () => {
    api.acceptModelLicence.mockResolvedValue(undefined);
    await openDialog();
    const accept = await screen.findByTestId('licence-accept');
    expect(accept).toBeDisabled();
    expect(
      screen.getByText(/settings.localModels.licence.version.*abababababab/)
    ).toBeInTheDocument();
    await fireEvent.click(screen.getByTestId('licence-confirm'));
    expect(accept).toBeEnabled();
    api.getLocalModelCatalog.mockResolvedValue(modelCatalog(model({ licence_accepted: true })));
    await fireEvent.click(accept);
    await waitFor(() =>
      expect(api.acceptModelLicence).toHaveBeenCalledWith('streaming', LICENCE_VERSION)
    );
    // The modelCatalog is re-read and the row now offers Install.
    const row = screen.getByTestId('local-model-streaming');
    await waitFor(() =>
      expect(
        within(row).getByRole('button', { name: /settings.localModels.install/ })
      ).toBeInTheDocument()
    );
    expect(toast.success).toHaveBeenCalled();
  });

  it('says to read the licence again when the version changed meanwhile', async () => {
    api.acceptModelLicence.mockRejectedValue({
      response: { data: { detail: { code: 'licence_version_changed' } } },
    });
    await openDialog();
    await fireEvent.click(await screen.findByTestId('licence-confirm'));
    await fireEvent.click(screen.getByTestId('licence-accept'));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'settings.localModels.error.licence_version_changed'
    );
    expect(toast.success).not.toHaveBeenCalled();
  });

  it('closes without a request when cancelled', async () => {
    await openDialog();
    await fireEvent.click(await screen.findByTestId('licence-cancel'));
    await waitFor(() => expect(screen.queryByTestId('licence-accept')).toBeNull());
    expect(api.acceptModelLicence).not.toHaveBeenCalled();
  });
});

const EN = 'nemotron-speech-streaming-en-0_6b';
const MULTI = 'nemotron-3_5-asr-streaming-0_6b';
const STREAM_VERSION = 'cd'.repeat(32);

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
  licence_version: STREAM_VERSION,
  serving: false,
  installed: false,
  install: null,
  ...over,
});

const streamingCatalog = (rows: unknown[]) => ({
  models: [],
  streaming_models: rows,
  profile: 'self_hosted',
  engine_reachable: true,
  installing: null,
  active_model: 'large-v3-turbo',
});

describe('live streaming models in the model library', () => {
  it('lists each model with its licence and offers Review licence until it is accepted', async () => {
    api.getLocalModelCatalog.mockResolvedValue(
      streamingCatalog([streaming(EN), streaming(MULTI, { licence_accepted: true, serving: true })])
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

  it('accepts the licence version it showed, then offers Install through the engine', async () => {
    api.getLocalModelCatalog
      .mockResolvedValueOnce(streamingCatalog([streaming(EN)]))
      .mockResolvedValue(streamingCatalog([streaming(EN, { licence_accepted: true })]));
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

    await waitFor(() => expect(api.acceptModelLicence).toHaveBeenCalledWith(EN, STREAM_VERSION));
    expect(api.getLocalModelCatalog).toHaveBeenCalledTimes(2);
    const accepted = await screen.findByTestId(`streaming-model-${EN}`);
    const install = await within(accepted).findByRole('button', {
      name: /settings.localModels.install/,
    });
    api.installLocalModel.mockResolvedValue({ model_id: EN, status: 'pulling' });
    await fireEvent.click(install);
    await waitFor(() => expect(api.installLocalModel).toHaveBeenCalledWith(EN));
  });

  it('says an installed model the engine does not run yet needs an engine restart', async () => {
    api.getLocalModelCatalog.mockResolvedValue(
      streamingCatalog([streaming(EN, { licence_accepted: true, installed: true })])
    );
    render(LocalModelLibrary, { props: { locked: false } });
    expect(await screen.findByTestId(`streaming-restart-${EN}`)).toHaveTextContent(
      'settings.localModels.restartHint'
    );
  });

  it('shows no streaming section when the server lists none', async () => {
    api.getLocalModelCatalog.mockResolvedValue(streamingCatalog([]));
    render(LocalModelLibrary, { props: { locked: false } });
    await screen.findByTestId('local-model-profile');
    expect(screen.queryByTestId('streaming-models')).toBeNull();
  });
});
