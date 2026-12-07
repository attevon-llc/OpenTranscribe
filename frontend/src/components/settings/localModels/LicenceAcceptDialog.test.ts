import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent, within } from '@testing-library/svelte';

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

const VERSION = 'ab'.repeat(32);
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
  licence_version: VERSION,
  downloaded: false,
  partial: false,
  present_bytes: 0,
  is_active: false,
  ...over,
});
const catalog = (m = model()) => ({
  models: [m],
  download: null,
  free_bytes: 50_000_000_000,
  cache_writable: true,
  active_model: 'small',
});

beforeEach(() => {
  vi.clearAllMocks();
  api.getLocalModelCatalog.mockResolvedValue(catalog());
});

async function openDialog() {
  render(LocalModelLibrary, { props: { locked: false } });
  const row = await screen.findByTestId('local-model-streaming');
  await fireEvent.click(
    within(row).getByRole('button', { name: /settings.localModels.licence.review/ })
  );
}

describe('model licence acceptance', () => {
  it('offers Review licence instead of Download until the licence is accepted', async () => {
    render(LocalModelLibrary, { props: { locked: false } });
    const row = await screen.findByTestId('local-model-streaming');
    expect(within(row).queryByRole('button', { name: /settings.localModels.download/ })).toBeNull();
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
    api.getLocalModelCatalog.mockResolvedValue(catalog(model({ licence_accepted: true })));
    await fireEvent.click(accept);
    await waitFor(() => expect(api.acceptModelLicence).toHaveBeenCalledWith('streaming', VERSION));
    // The catalog is re-read and the row now offers Download.
    const row = screen.getByTestId('local-model-streaming');
    await waitFor(() =>
      expect(
        within(row).getByRole('button', { name: /settings.localModels.download/ })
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
