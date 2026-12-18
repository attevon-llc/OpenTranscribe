import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const mocks = await vi.hoisted(() => import('$testMocks/asrTabsFixtures'));
vi.mock('$lib/api/asrSettings', () => mocks.asrSettingsModule());
vi.mock('$lib/api/transcriptionSettings', () => mocks.transcriptionSettingsModule());
vi.mock('$stores/toast');
vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyWithVarsLocale());

vi.mock('$lib/api/registrySettings', async () =>
  (await import('$testMocks/authSettingsMocks')).emptyRegistrySettingsMock()
);
import { asrApi, speakerApi, ASR_PROVIDERS, asrConfig, cardOf } from '$testMocks/asrTabsFixtures';
import { toastStore } from '$stores/toast';
import AsrTabsHost from './AsrTabsTestHost.svelte';
import { issue } from '$lib/settings/pipelineViewFixtures';

const toast = vi.mocked(toastStore);

beforeEach(() => {
  vi.clearAllMocks();
  asrApi.getProviders.mockResolvedValue({ providers: ASR_PROVIDERS });
  asrApi.getSettings.mockResolvedValue({
    configurations: [asrConfig('a'), asrConfig('b')],
    shared_configurations: [],
    active_configuration_uuid: 'a',
    active_configuration_id: 'a',
    total: 2,
  });
  asrApi.getActiveLocalModel.mockResolvedValue(null);
  asrApi.getStatus.mockResolvedValue({ deployment_mode: 'full' });
  speakerApi.getTranscriptionSettings.mockResolvedValue({
    diarization_source: 'asr_config',
    diarization_asr_config_uuid: 'b',
  });
});

async function renderLoaded() {
  const result = render(AsrTabsHost, { props: { isAdmin: false } });
  await waitFor(() => expect(result.container.querySelectorAll('.config-card').length).toBe(2));
  return result;
}
const adapter = (c: HTMLElement, uuid: string) =>
  cardOf(c, uuid).querySelector('[data-testid="badge-adapter"]');
const conflict = (code: string) => ({
  response: { status: 409, data: { detail: { code, message: 'raw server sentence' } } },
});
/** Delete is in the row's overflow menu (ui/CardMenu, portalled to <body>). */
async function deleteRow(c: HTMLElement, uuid: string) {
  await fireEvent.click(cardOf(c, uuid).querySelector('.menu-trigger') as HTMLElement);
  await fireEvent.click(
    await waitFor(() => {
      const item = document.querySelector('[data-testid="asr-row-delete"]');
      expect(item).not.toBeNull();
      return item as HTMLElement;
    })
  );
}
async function confirmDelete() {
  await fireEvent.click(
    await waitFor(() => {
      const el = document.querySelector('[data-testid="confirm-dialog-confirm"]');
      expect(el).not.toBeNull();
      return el as HTMLElement;
    })
  );
}

describe('deleting a config that was the speaker detector', () => {
  it('says speaker detection is back to Automatic and drops the extra-billing badge', async () => {
    asrApi.deleteConfig.mockResolvedValue({
      deleted: true,
      diarizer_source_reverted: true,
      pipeline_issues: [],
      message: 'ok',
      config_uuid: 'a',
    });
    const { container } = await renderLoaded();
    expect(adapter(container, 'b')).not.toBeNull();

    await deleteRow(container, 'b');
    await confirmDelete();

    await waitFor(() =>
      expect(toast.info).toHaveBeenCalledWith('settings.asrProvider.diarizerReverted', 8000)
    );
    expect(container.querySelector('[data-testid="badge-adapter"]')).toBeNull();
  });

  it('names a problem the deletion leaves, from its code and not the server text', async () => {
    asrApi.deleteConfig.mockResolvedValue({
      deleted: true,
      diarizer_source_reverted: false,
      pipeline_issues: [issue('asr_no_timing_for_speakers', 'error')],
      message: 'ok',
      config_uuid: null,
    });
    const { container } = await renderLoaded();
    await deleteRow(container, 'b');
    await confirmDelete();

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        'settings.pipeline.issue.asr_no_timing_for_speakers',
        8000
      )
    );
    expect(toast.warning).not.toHaveBeenCalled();
    expect(JSON.stringify(toast.error.mock.calls)).not.toContain('raw server sentence');
  });

  it('explains a lite refusal to delete the last provider by its code', async () => {
    asrApi.deleteConfig.mockRejectedValue(conflict('local_asr_unavailable'));
    const { container } = await renderLoaded();
    await deleteRow(container, 'b');
    await confirmDelete();
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        'settings.pipeline.issue.local_asr_unavailable',
        5000
      )
    );
  });
});

describe('switching the active provider', () => {
  it('reports what the new provider does to speaker detection', async () => {
    asrApi.setActive.mockResolvedValue({
      message: 'ok',
      config_uuid: 'b',
      pipeline_issues: [issue('segment_timing_only', 'warning')],
    });
    const { container } = await renderLoaded();
    await fireEvent.click(cardOf(container, 'b').querySelector('.btn-activate') as HTMLElement);
    await waitFor(() =>
      expect(toast.warning).toHaveBeenCalledWith(
        'settings.pipeline.issue.segment_timing_only',
        8000
      )
    );
  });

  it('shows the refusal sentence for its code when the switch cannot run', async () => {
    asrApi.setActive.mockRejectedValue(conflict('asr_no_timing_for_speakers'));
    const { container } = await renderLoaded();
    await fireEvent.click(cardOf(container, 'b').querySelector('.btn-activate') as HTMLElement);
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        'settings.pipeline.issue.asr_no_timing_for_speakers',
        5000
      )
    );
  });

  it('falls back to the generic message for a refusal with no known code', async () => {
    asrApi.setActive.mockRejectedValue(conflict('unheard_of'));
    const { container } = await renderLoaded();
    await fireEvent.click(cardOf(container, 'b').querySelector('.btn-activate') as HTMLElement);
    await waitFor(() => expect(toast.error).toHaveBeenCalledOnce());
    expect(toast.error.mock.lastCall?.[0]).not.toContain('raw server sentence');
  });
});

describe('with the second configuration switched off and no chosen speaker detector', () => {
  beforeEach(() => {
    asrApi.getSettings.mockResolvedValue({
      configurations: [asrConfig('a'), asrConfig('b', false)],
      shared_configurations: [],
      active_configuration_uuid: 'a',
      active_configuration_id: 'a',
      total: 2,
    });
    speakerApi.getTranscriptionSettings.mockResolvedValue({
      diarization_source: 'default',
      diarization_asr_config_uuid: null,
    });
  });

  const toggleOf = (c: HTMLElement, uuid: string) =>
    cardOf(c, uuid).querySelector<HTMLInputElement>('[data-testid="asr-enabled-toggle"]')!;

  describe('the per-configuration on/off switch', () => {
    it('shows each configuration as on or off', async () => {
      const { container } = await renderLoaded();

      expect(toggleOf(container, 'a').checked).toBe(true);
      expect(toggleOf(container, 'b').checked).toBe(false);
    });

    it('turns a configuration off through the API and drops the active badge', async () => {
      asrApi.setEnabled.mockResolvedValue(asrConfig('a', false));
      const { container } = await renderLoaded();

      await fireEvent.click(toggleOf(container, 'a'));

      await waitFor(() => expect(asrApi.setEnabled).toHaveBeenCalledWith('a', false));
      await waitFor(() =>
        expect(toast.success).toHaveBeenCalledWith('settings.asrProvider.enableOff', 3000)
      );
      expect(cardOf(container, 'a').querySelector('.active-badge')).toBeNull();
    });

    it('turns an off configuration on', async () => {
      asrApi.setEnabled.mockResolvedValue(asrConfig('b', true));
      const { container } = await renderLoaded();

      await fireEvent.click(toggleOf(container, 'b'));

      await waitFor(() => expect(asrApi.setEnabled).toHaveBeenCalledWith('b', true));
      await waitFor(() => expect(toggleOf(container, 'b').checked).toBe(true));
    });

    it('puts the switch back and names the reason when the server refuses', async () => {
      asrApi.setEnabled.mockRejectedValue({
        response: {
          status: 409,
          data: { detail: { code: 'local_asr_unavailable', message: 'raw server sentence' } },
        },
      });
      const { container } = await renderLoaded();

      await fireEvent.click(toggleOf(container, 'a'));

      await waitFor(() => expect(toast.error).toHaveBeenCalled());
      expect(toast.error.mock.lastCall?.[0]).not.toContain('raw server sentence');
      expect(toggleOf(container, 'a').checked).toBe(true);
      expect(cardOf(container, 'a').querySelector('.active-badge')).not.toBeNull();
    });
  });

  describe('the switch text is part of the control', () => {
    it('clicking the "enabled" text flips the switch', async () => {
      asrApi.setEnabled.mockResolvedValue(asrConfig('a', false));
      const { container } = await renderLoaded();

      const card = cardOf(container, 'a');
      await fireEvent.click(card.querySelector('label[for^="asr-enabled-label-"]')!);

      await waitFor(() => expect(asrApi.setEnabled).toHaveBeenCalledWith('a', false));
      expect(toggleOf(container, 'a').getAttribute('role')).toBe('switch');
    });
  });
});
