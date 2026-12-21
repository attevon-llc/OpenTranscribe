import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent, within } from '@testing-library/svelte';

const api = vi.hoisted(() => ({
  getLocalModelCatalog: vi.fn(),
  installLocalModel: vi.fn(),
  cancelLocalModelInstall: vi.fn(),
  uninstallLocalModel: vi.fn(),
  setLocalModelPrecision: vi.fn(),
}));
const asr = vi.hoisted(() => ({
  setLocalModel: vi.fn(),
  getActiveLocalModel: vi.fn(),
}));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn() }));

vi.mock('$lib/api/localModels', () => api);
vi.mock('$lib/api/asrSettings', () => ({ ASRSettingsApi: asr }));
vi.mock('$stores/toast', () => ({ toastStore: toast }));
vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).keyColonVarsLocale()
);

import LocalModelLibrary from './LocalModelLibrary.svelte';

const model = (id: string, over: Record<string, unknown> = {}) => ({
  id,
  display_name: id,
  repo_id: `Systran/faster-whisper-${id}`,
  approx_bytes: 3_100_000_000,
  vram_hint_gb: 10,
  language_support: 'multilingual',
  supports_translation: true,
  is_default: false,
  family: 'whisper',
  language_count: 99,
  timestamp_grid_ms: 20,
  licence_id: 'MIT',
  licence_url: 'https://example.com/licence',
  commercial_use: true,
  restricted: false,
  recommended_for: [],
  licence_acceptance_required: false,
  licence_accepted: true,
  licence_version: null,
  installed: false,
  served: false,
  install: null,
  is_active: false,
  ...over,
});

const catalog = (over: Record<string, unknown> = {}) => ({
  models: [
    model('large-v3'),
    model('tiny', { approx_bytes: 75_000_000, installed: true, served: true }),
    model('small', { installed: true, served: true, is_active: true }),
  ],
  profile: 'self_hosted',
  engine_reachable: true,
  installing: null,
  active_model: 'small',
  ...over,
});

const job = (over: Record<string, unknown> = {}) => ({
  model_id: 'large-v3',
  status: 'pulling',
  bytes_done: 400_000_000,
  bytes_total: 1_000_000_000,
  percent: 40,
  error_code: null,
  ...over,
});

/** The catalog while the engine installs large-v3 (`over` changes its job). */
const installing = (over: Record<string, unknown> = {}) =>
  catalog({
    installing: 'large-v3',
    models: [
      model('large-v3', { install: job(over) }),
      model('tiny', { installed: true, served: true }),
    ],
  });

beforeEach(() => {
  vi.clearAllMocks();
  api.getLocalModelCatalog.mockResolvedValue(catalog());
});

afterEach(() => vi.useRealTimers());

describe('LocalModelLibrary', () => {
  it("lists every catalog model with the engine's install state", async () => {
    render(LocalModelLibrary);
    const large = await screen.findByTestId('local-model-large-v3');
    expect(within(large).getAllByText('settings.localModels.status.notInstalled')).not.toHaveLength(
      0
    );
    expect(
      within(large).getByRole('button', { name: /settings.localModels.install/ })
    ).toBeEnabled();
    // A Whisper model that is not installed offers to download it and switch to it.
    expect(
      within(large).getByRole('button', { name: /settings.localModels.downloadAndUse/ })
    ).toBeEnabled();
    expect(
      within(large).queryByRole('button', { name: /settings.localModels.activate/ })
    ).toBeNull();
    const tiny = screen.getByTestId('local-model-tiny');
    expect(within(tiny).getAllByText('settings.localModels.status.installed')).not.toHaveLength(0);
    expect(within(tiny).queryByRole('button', { name: /settings.localModels.install/ })).toBeNull();
    const small = screen.getByTestId('local-model-small');
    expect(
      within(small).queryByRole('button', { name: /settings.localModels.activate/ })
    ).toBeNull();
  });

  it('asks the engine to install the chosen model and shows its progress', async () => {
    api.installLocalModel.mockResolvedValue(job({ percent: 0, bytes_done: 0 }));
    render(LocalModelLibrary);
    const row = await screen.findByTestId('local-model-large-v3');
    api.getLocalModelCatalog.mockResolvedValue(installing());

    await fireEvent.click(
      within(row).getByRole('button', { name: /settings.localModels.install/ })
    );

    expect(api.installLocalModel).toHaveBeenCalledWith('large-v3');
    const bar = await within(row).findByRole('progressbar');
    expect(bar).toHaveAttribute('aria-valuenow', '40');
    expect(within(row).getByText(/settings.localModels.ofBytes.*400 MB.*1 GB/)).toBeInTheDocument();
    // One install at a time: the other rows' Install is disabled while it runs.
    expect(
      within(screen.getByTestId('local-model-tiny')).queryByRole('button', {
        name: /settings.localModels.install/,
      })
    ).toBeNull();
  });

  it('disables Install on the other rows while an install runs, and Cancel stops it', async () => {
    api.getLocalModelCatalog.mockResolvedValue(
      catalog({
        installing: 'large-v3',
        models: [model('large-v3', { install: job() }), model('base')],
      })
    );
    api.cancelLocalModelInstall.mockResolvedValue({ model_id: 'large-v3', cancelled: true });
    render(LocalModelLibrary);
    const row = await screen.findByTestId('local-model-large-v3');
    expect(
      within(screen.getByTestId('local-model-base')).getByRole('button', {
        name: /settings.localModels.install/,
      })
    ).toBeDisabled();

    await fireEvent.click(
      within(row).getByRole('button', { name: /settings.localModels.cancelInstall/ })
    );
    expect(api.cancelLocalModelInstall).toHaveBeenCalledWith('large-v3');
  });

  it('renders a refused install as a fixed sentence, not server text', async () => {
    api.installLocalModel.mockRejectedValue({
      response: {
        status: 409,
        data: {
          detail: { code: 'model_install_in_progress', message: 'SERVER TEXT MUST NOT APPEAR' },
        },
      },
    });
    render(LocalModelLibrary);
    const row = await screen.findByTestId('local-model-large-v3');
    await fireEvent.click(
      within(row).getByRole('button', { name: /settings.localModels.install/ })
    );

    const alert = await within(row).findByRole('alert');
    expect(alert).toHaveTextContent('settings.localModels.error.model_install_in_progress');
    expect(screen.queryByText(/SERVER TEXT/)).toBeNull();
  });

  it('re-reads the catalog every few seconds while an install runs, toasts the finish, then stops', async () => {
    vi.useFakeTimers();
    api.getLocalModelCatalog.mockResolvedValue(installing());
    render(LocalModelLibrary);
    await vi.advanceTimersByTimeAsync(0);
    expect(api.getLocalModelCatalog).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(3100);
    expect(api.getLocalModelCatalog).toHaveBeenCalledTimes(2);

    api.getLocalModelCatalog.mockResolvedValue(
      catalog({
        models: [
          model('large-v3', {
            installed: true,
            install: job({ status: 'installed', percent: 100 }),
          }),
        ],
      })
    );
    await vi.advanceTimersByTimeAsync(3000);
    const callsAtFinish = api.getLocalModelCatalog.mock.calls.length;
    expect(toast.success).toHaveBeenCalledWith(
      'settings.localModels.toast.installed:{"model":"large-v3"}'
    );

    await vi.advanceTimersByTimeAsync(10_000);
    expect(api.getLocalModelCatalog.mock.calls.length).toBe(callsAtFinish);
  });

  it("shows a failed install by the engine's code and toasts it", async () => {
    vi.useFakeTimers();
    api.getLocalModelCatalog.mockResolvedValue(installing());
    render(LocalModelLibrary);
    await vi.advanceTimersByTimeAsync(0);
    api.getLocalModelCatalog.mockResolvedValue(
      catalog({
        models: [
          model('large-v3', {
            install: job({ status: 'failed', error_code: 'install_hash_mismatch' }),
          }),
        ],
      })
    );
    await vi.advanceTimersByTimeAsync(3100);
    vi.useRealTimers();

    const row = screen.getByTestId('local-model-large-v3');
    expect(await within(row).findByRole('alert')).toHaveTextContent(
      'settings.localModels.error.install_hash_mismatch'
    );
    expect(toast.error).toHaveBeenCalledWith(
      'settings.localModels.toast.failed:{"model":"large-v3"}'
    );
  });

  it('says when a model needs an engine restart and when the engine cannot be asked', async () => {
    api.getLocalModelCatalog.mockResolvedValue(
      catalog({
        engine_reachable: false,
        models: [model('large-v3', { installed: true, served: false })],
      })
    );
    render(LocalModelLibrary);
    expect(await screen.findByTestId('local-model-restart-large-v3')).toHaveTextContent(
      'settings.localModels.restartHint'
    );
    expect(screen.getByTestId('local-model-engine-unreachable')).toBeInTheDocument();
  });
});

describe('LocalModelLibrary removal', () => {
  it('removes an installed model after confirmation, toasts it and re-reads the catalog', async () => {
    api.uninstallLocalModel.mockResolvedValue({ model_id: 'tiny', removed: true });
    render(LocalModelLibrary);
    const row = await screen.findByTestId('local-model-tiny');
    expect(
      within(screen.getByTestId('local-model-small')).queryByRole('button', {
        name: /settings.localModels.uninstall/,
      })
    ).toBeNull();

    await fireEvent.click(
      within(row).getByRole('button', { name: /settings.localModels.uninstall/ })
    );
    expect(api.uninstallLocalModel).not.toHaveBeenCalled();
    await fireEvent.click(await screen.findByTestId('confirm-dialog-confirm'));

    await waitFor(() => expect(api.uninstallLocalModel).toHaveBeenCalledWith('tiny'));
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    expect(api.getLocalModelCatalog).toHaveBeenCalledTimes(2);
  });

  it('shows a refused removal as the fixed sentence of its code', async () => {
    api.uninstallLocalModel.mockRejectedValue({
      response: { data: { detail: { code: 'local_model_in_use', message: 'server text' } } },
    });
    render(LocalModelLibrary);
    const row = await screen.findByTestId('local-model-tiny');
    await fireEvent.click(
      within(row).getByRole('button', { name: /settings.localModels.uninstall/ })
    );
    await fireEvent.click(await screen.findByTestId('confirm-dialog-confirm'));

    expect(await within(row).findByRole('alert')).toHaveTextContent(
      'settings.localModels.error.local_model_in_use'
    );
    expect(screen.queryByText('server text')).toBeNull();
  });
});

describe('LocalModelLibrary precision', () => {
  const precisions = [
    { precision: 'fp16', is_default: true, trade: null },
    { precision: 'int8', is_default: false, trade: null },
  ];
  const withPrecisions = () =>
    catalog({
      models: [model('tiny', { installed: true, served: true, precision: 'fp16', precisions })],
    });

  async function chooseInt8() {
    const select = (await screen.findByTestId('precision-select-tiny')) as HTMLSelectElement;
    select.value = 'int8';
    await fireEvent.change(select);
    await fireEvent.click(await screen.findByTestId('precision-confirm'));
  }

  it('asks the engine for the confirmed precision and re-reads the catalog', async () => {
    api.getLocalModelCatalog.mockResolvedValue(withPrecisions());
    api.setLocalModelPrecision.mockResolvedValue(job({ model_id: 'tiny', status: 'exporting' }));
    render(LocalModelLibrary);
    await chooseInt8();
    await waitFor(() => expect(api.setLocalModelPrecision).toHaveBeenCalledWith('tiny', 'int8'));
    await waitFor(() => expect(api.getLocalModelCatalog).toHaveBeenCalledTimes(2));
  });

  it('shows a refused precision as the fixed sentence of its code', async () => {
    api.getLocalModelCatalog.mockResolvedValue(withPrecisions());
    api.setLocalModelPrecision.mockRejectedValue({
      response: { data: { detail: { code: 'precision_unsupported', message: 'server text' } } },
    });
    render(LocalModelLibrary);
    await chooseInt8();
    const row = screen.getByTestId('local-model-tiny');
    expect(await within(row).findByRole('alert')).toHaveTextContent(
      'settings.localModels.error.precision_unsupported'
    );
    expect(screen.queryByText('server text')).toBeNull();
  });
});

describe('LocalModelLibrary download and use', () => {
  const served = () =>
    catalog({
      models: [
        model('large-v3', { installed: true, served: true }),
        model('small', { installed: true, served: true, is_active: true }),
      ],
    });

  async function downloadAndUse() {
    api.installLocalModel.mockResolvedValue(job({ percent: 0, bytes_done: 0 }));
    render(LocalModelLibrary);
    const row = await screen.findByTestId('local-model-large-v3');
    api.getLocalModelCatalog.mockResolvedValue(installing());
    await fireEvent.click(
      within(row).getByRole('button', { name: /settings.localModels.downloadAndUse/ })
    );
    expect(api.installLocalModel).toHaveBeenCalledWith('large-v3');
    await within(row).findByRole('progressbar');
    expect(asr.setLocalModel).not.toHaveBeenCalled();
  }

  it('installs the model, then makes it the active one once the engine serves it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    asr.setLocalModel.mockResolvedValue({ model_name: 'large-v3', message: 'ok' });
    await downloadAndUse();
    api.getLocalModelCatalog.mockResolvedValue(served());
    await vi.advanceTimersByTimeAsync(3000);
    await waitFor(() => expect(asr.setLocalModel).toHaveBeenCalledWith('large-v3'));
    expect(
      await screen.findByText('settings.localModels.activated:{"model":"large-v3"}')
    ).toBeInTheDocument();
  });

  it('keeps the active model and says so when the install fails', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await downloadAndUse();
    api.getLocalModelCatalog.mockResolvedValue(
      catalog({
        models: [
          model('large-v3', { install: job({ status: 'failed', error_code: 'disk_full' }) }),
          model('small', { installed: true, served: true, is_active: true }),
        ],
      })
    );
    await vi.advanceTimersByTimeAsync(3000);
    expect(
      await screen.findByText('settings.localModels.switchKept:{"model":"large-v3"}')
    ).toBeInTheDocument();
    expect(asr.setLocalModel).not.toHaveBeenCalled();
  });
});

describe('LocalModelLibrary activation', () => {
  it('sets the model on one click, with no confirmation dialog and no restart', async () => {
    asr.setLocalModel.mockResolvedValue({ model_name: 'tiny', message: 'ok' });
    const onActivated = vi.fn();
    render(LocalModelLibrary, { events: { activated: onActivated } });

    const row = await screen.findByTestId('local-model-tiny');
    await fireEvent.click(
      within(row).getByRole('button', { name: /settings.localModels.activate/ })
    );

    expect(
      await screen.findByText('settings.localModels.activated:{"model":"tiny"}')
    ).toBeInTheDocument();
    expect(asr.setLocalModel).toHaveBeenCalledWith('tiny');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(onActivated).toHaveBeenCalledTimes(1);
  });

  it('shows the fixed sentence when the model was refused', async () => {
    asr.setLocalModel.mockRejectedValue({
      response: {
        status: 409,
        data: { detail: { code: 'local_model_not_installed', message: 'SERVER' } },
      },
    });
    render(LocalModelLibrary);
    const row = await screen.findByTestId('local-model-tiny');
    await fireEvent.click(
      within(row).getByRole('button', { name: /settings.localModels.activate/ })
    );

    expect(
      await screen.findByText('settings.localModels.error.local_model_not_installed')
    ).toBeInTheDocument();
    expect(screen.queryByText(/settings.localModels.activated/)).toBeNull();
  });
  describe('licences, recommendations and the profile (D4)', () => {
    const crisper = () =>
      model('crisper', {
        licence_id: 'CC-BY-NC-4.0',
        licence_url: 'https://huggingface.co/nyrahealth/CrisperWhisper',
        commercial_use: false,
        restricted: true,
      });

    it('shows the licence on every row, marks a non-commercial one, and shows recommendations', async () => {
      api.getLocalModelCatalog.mockResolvedValue(
        catalog({
          models: [model('large-v3', { recommended_for: ['translation'] }), crisper()],
        })
      );
      render(LocalModelLibrary);
      const open = await screen.findByTestId('local-model-large-v3');
      expect(within(open).getByText('MIT')).toBeInTheDocument();
      expect(within(open).getByTestId('recommended-translation')).toBeInTheDocument();
      const blocked = screen.getByTestId('local-model-crisper');
      expect(
        within(blocked).getByText(/CC-BY-NC-4\.0 - settings\.localModels\.licence\.nonCommercial/)
      ).toBeInTheDocument();
      expect(within(blocked).queryByTestId(/^recommended-/)).toBeNull();
    });

    it('shows the profile, read-only', async () => {
      api.getLocalModelCatalog.mockResolvedValue(catalog({ profile: 'hosted' }));
      render(LocalModelLibrary);
      expect(await screen.findByTestId('local-model-profile')).toHaveTextContent(
        'settings.localModels.profile.hosted'
      );
    });

    it('installs a restricted model only after the licence is acknowledged, and sends its id', async () => {
      api.getLocalModelCatalog.mockResolvedValue(catalog({ models: [crisper()] }));
      api.installLocalModel.mockResolvedValue(job({ model_id: 'crisper' }));
      render(LocalModelLibrary);
      const row = await screen.findByTestId('local-model-crisper');
      await fireEvent.click(
        within(row).getByRole('button', { name: /settings.localModels.install/ })
      );
      expect(api.installLocalModel).not.toHaveBeenCalled();

      await fireEvent.click(await screen.findByTestId('restricted-confirm'));
      await fireEvent.click(screen.getByTestId('restricted-download'));
      await waitFor(() =>
        expect(api.installLocalModel).toHaveBeenCalledWith('crisper', 'CC-BY-NC-4.0')
      );
    });

    it('cancelling the acknowledgement starts nothing', async () => {
      api.getLocalModelCatalog.mockResolvedValue(catalog({ models: [crisper()] }));
      render(LocalModelLibrary);
      const row = await screen.findByTestId('local-model-crisper');
      await fireEvent.click(
        within(row).getByRole('button', { name: /settings.localModels.install/ })
      );
      await fireEvent.click(await screen.findByTestId('restricted-cancel'));
      expect(api.installLocalModel).not.toHaveBeenCalled();
    });
  });
});
