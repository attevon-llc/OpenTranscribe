/**
 * The Cloud providers tab: saved provider configurations (own and shared), the active one,
 * and the actions on them. The API key is write-only: a row shows the provider, model and
 * state, never a key. Deleting needs a confirmation; a failed call is reported and the list
 * is left as it was.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { writable } from 'svelte/store';

vi.mock('$stores/toast');
vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en' })
);
vi.mock('$components/settings/ASRConfigModal.svelte', async () => ({
  default: (await import('$testMocks/EmptyComponent.svelte')).default,
}));
vi.mock('$components/settings/RegistryEnvNote.svelte', async () => ({
  default: (await import('$testMocks/EmptyComponent.svelte')).default,
}));

const api = vi.hoisted(() => ({
  setActive: vi.fn(),
  testSavedConfig: vi.fn(),
  toggleShare: vi.fn(),
  setEnabled: vi.fn(),
  deleteConfig: vi.fn(),
  deleteAll: vi.fn(),
  getProviderDisplayName: (p: string) => p,
}));
vi.mock('$lib/api/asrSettings', () => ({ ASRSettingsApi: api }));

import AsrCloudProviders from './AsrCloudProviders.svelte';
import { toastStore } from '$stores/toast';
import type { AsrSettingsState, AsrSettingsStore } from '$lib/settings/asrSettingsState';
import { ASR_PROVIDERS, asrConfig } from '$testMocks/asrTabsFixtures';

const toast = vi.mocked(toastStore);

function fakeStore(over: Partial<AsrSettingsState> = {}) {
  const state = writable<AsrSettingsState>({
    loaded: true,
    loading: false,
    loadFailed: false,
    providers: ASR_PROVIDERS,
    configurations: [asrConfig('a'), asrConfig('b')],
    sharedConfigurations: [],
    activeConfigurationId: 'a',
    usingLocalDefault: false,
    isLite: false,
    diarizationSource: null,
    diarizerConfigUuid: null,
    activeLocalModel: '',
    localModelInfo: null,
    localModelReplacement: null,
    ...over,
  } as AsrSettingsState);
  const store = {
    subscribe: state.subscribe,
    ensureLoaded: vi.fn().mockResolvedValue(undefined),
    reload: vi.fn().mockResolvedValue(undefined),
    refreshLocalModel: vi.fn().mockResolvedValue(undefined),
    update: (change: (s: AsrSettingsState) => AsrSettingsState) => state.update(change),
  } satisfies AsrSettingsStore;
  return store;
}

const rowOf = (name: string) => screen.getByText(name).closest('li')!;
const isActive = (name: string) => rowOf(name).querySelector('.active-badge') !== null;

async function pickMenu(name: string, testId: string) {
  await fireEvent.click(screen.getByRole('button', { name: `More actions for ${name}` }));
  await fireEvent.click(await screen.findByTestId(testId));
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('AsrCloudProviders', () => {
  it('lists the saved providers, marks the active one and shows no key', () => {
    render(AsrCloudProviders, { asr: fakeStore() });

    expect(isActive('cfg-a')).toBe(true);
    expect(isActive('cfg-b')).toBe(false);
    expect(rowOf('cfg-b')).toHaveTextContent('nova-3');
    expect(screen.getByRole('button', { name: 'Set Active' })).toBeInTheDocument();
    expect(document.body.innerHTML).not.toMatch(/api[_-]?key/i);
  });

  it('shows the empty state with an add button when nothing is saved', () => {
    render(AsrCloudProviders, { asr: fakeStore({ configurations: [] }) });

    expect(screen.getByText('No ASR Configurations')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Add Provider/ })).toBeInTheDocument();
  });

  it('shows shared configurations separately, without edit or delete', async () => {
    render(AsrCloudProviders, {
      asr: fakeStore({
        configurations: [],
        sharedConfigurations: [{ ...asrConfig('s'), owner_name: 'Olive' }] as never,
      }),
    });

    expect(rowOf('cfg-s')).toHaveTextContent('Olive');
    await fireEvent.click(screen.getByRole('button', { name: 'More actions for cfg-s' }));
    expect(await screen.findByTestId('asr-row-test')).toBeInTheDocument();
    expect(screen.queryByTestId('asr-row-delete')).toBeNull();
    expect(screen.queryByTestId('asr-row-edit')).toBeNull();
  });

  it('sets a provider active and moves the Active badge', async () => {
    api.setActive.mockResolvedValue({ diarizer_source_reverted: false, pipeline_issues: [] });
    render(AsrCloudProviders, { asr: fakeStore() });

    await fireEvent.click(screen.getByRole('button', { name: 'Set Active' }));

    await waitFor(() => expect(api.setActive).toHaveBeenCalledWith('b'));
    await waitFor(() => expect(isActive('cfg-b')).toBe(true));
    expect(isActive('cfg-a')).toBe(false);
  });

  it('leaves the active provider unchanged and reports it when activation fails', async () => {
    api.setActive.mockRejectedValue({ response: { status: 500, data: { detail: 'boom' } } });
    render(AsrCloudProviders, { asr: fakeStore() });

    await fireEvent.click(screen.getByRole('button', { name: 'Set Active' }));

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(isActive('cfg-a')).toBe(true);
    expect(isActive('cfg-b')).toBe(false);
  });

  it('tests a saved connection and reports the result with the provider name', async () => {
    api.testSavedConfig.mockResolvedValue({ success: true, message: 'Connected' });
    const asr = fakeStore();
    render(AsrCloudProviders, { asr });

    await pickMenu('cfg-b', 'asr-row-test');

    await waitFor(() => expect(api.testSavedConfig).toHaveBeenCalledWith('b'));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('cfg-b: Connected', 5000));
    expect(asr.reload).toHaveBeenCalled();
  });

  it('reports a failed connection test as an error', async () => {
    api.testSavedConfig.mockResolvedValue({ success: false, message: 'Bad key' });
    render(AsrCloudProviders, { asr: fakeStore() });

    await pickMenu('cfg-b', 'asr-row-test');

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('cfg-b: Bad key', 8000));
  });

  it('deletes only after the confirmation', async () => {
    api.deleteConfig.mockResolvedValue({ diarizer_source_reverted: false, pipeline_issues: [] });
    const asr = fakeStore();
    render(AsrCloudProviders, { asr });

    await pickMenu('cfg-b', 'asr-row-delete');
    expect(api.deleteConfig).not.toHaveBeenCalled();
    expect(await screen.findByText(/cfg-b/, { selector: '#modal-message' })).toBeInTheDocument();
    await fireEvent.click(screen.getByTestId('confirm-dialog-confirm'));

    await waitFor(() => expect(api.deleteConfig).toHaveBeenCalledWith('b'));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('"cfg-b" deleted'));
    expect(asr.reload).toHaveBeenCalled();
  });

  it('cancelling the delete confirmation deletes nothing', async () => {
    render(AsrCloudProviders, { asr: fakeStore() });

    await pickMenu('cfg-b', 'asr-row-delete');
    await fireEvent.click(await screen.findByTestId('confirm-dialog-cancel'));

    expect(api.deleteConfig).not.toHaveBeenCalled();
  });

  it('delete all asks first and then empties the list', async () => {
    api.deleteAll.mockResolvedValue({ diarizer_source_reverted: false, pipeline_issues: [] });
    render(AsrCloudProviders, { asr: fakeStore() });

    await fireEvent.click(screen.getByRole('button', { name: 'Delete All Configurations' }));
    expect(api.deleteAll).not.toHaveBeenCalled();
    await fireEvent.click(await screen.findByTestId('confirm-dialog-confirm'));

    await waitFor(() => expect(api.deleteAll).toHaveBeenCalledTimes(1));
    expect(await screen.findByText('No ASR Configurations')).toBeInTheDocument();
  });

  it('turning the active provider off falls back to the default', async () => {
    api.setEnabled.mockResolvedValue({});
    render(AsrCloudProviders, { asr: fakeStore() });

    const toggle = within(rowOf('cfg-a')).getByRole('switch');
    await fireEvent.click(toggle);

    await waitFor(() => expect(api.setEnabled).toHaveBeenCalledWith('a', false));
    await waitFor(() => expect(isActive('cfg-a')).toBe(false));
  });

  it('loads the settings on mount and reports a failed load', async () => {
    const asr = fakeStore({ loaded: false });
    asr.ensureLoaded.mockRejectedValue({ response: { data: { detail: 'unreachable' } } });
    render(AsrCloudProviders, { asr });

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('unreachable', 5000));
  });

  it('tells a non-admin when no cloud provider is enabled by policy', () => {
    render(AsrCloudProviders, {
      asr: fakeStore({
        providers: [{ ...ASR_PROVIDERS[0], id: 'local', provider: 'local' }] as never,
      }),
      isAdmin: false,
    });

    expect(screen.getByTestId('asr-policy-none-enabled')).toBeInTheDocument();
  });
});
