/**
 * The seams between `SettingsModal.svelte` and the modules it was split into: what a section
 * panel's events do to the modal (badge count, confirmation, processing details), the support
 * access refresh, the landing-section fallback and the pipeline-overview invalidation.
 */
import { describe, it, expect, vi, beforeAll, beforeEach, afterEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const mocks = await vi.hoisted(() => import('$testMocks/settingsModalMocks'));
vi.mock('$lib/axios', () => mocks.axiosModule());
vi.mock('$stores/auth/auth', () => mocks.authUserMock());
vi.mock('$stores/toast');
vi.mock('$stores/locale');
vi.mock('$lib/api/userSettings', () => mocks.userSettingsModule());
const supportApi = vi.hoisted(() => ({ listRequests: vi.fn() }));
vi.mock('$lib/api/supportAccess', () => ({ SupportAccessApi: supportApi }));
vi.mock('$lib/api/userApprovals', () => mocks.userApprovalsMock());
const sectionData = vi.hoisted(() => ({ invalidate: vi.fn() }));
vi.mock('$lib/settings/sectionData', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/settings/sectionData')>()),
  invalidateSectionData: sectionData.invalidate,
}));
vi.mock('$lib/settings/sectionLoaders', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/settings/sectionLoaders')>()),
  startIdlePrefetch: vi.fn(() => () => {}),
}));

import SettingsModal from './SettingsModal.svelte';
import SectionEventStub from './settingsModal/SectionEventStub.svelte';
import { user as mockUser } from '$stores/auth/auth';
import { settingsModalStore } from '$stores/settingsModalStore';
import { capabilities } from '$stores/capabilities';
import { SUPPORT_ACCESS_EVENT } from '$lib/supportAccess/events';
import { SectionDataKey } from '$lib/settings/sectionData';
import { sectionLoaders } from '$lib/settings/sectionLoaders';
import { RECORDING_SETTINGS, mockAxios, mockUserSettingsApi } from '$testMocks/settingsModalMocks';
import { resetAppStores } from '$testMocks/app-state.svelte';

const loaders = sectionLoaders as unknown as Record<string, () => Promise<unknown>>;
const original = { ...loaders };

function setUser(role: 'user' | 'admin' | 'super_admin') {
  (mockUser as unknown as { set: (value: { role: string }) => void }).set({ role });
}

function setCaps(over: Record<string, unknown> = {}) {
  capabilities.set({
    edition: 'community',
    loaded: true,
    capabilities: {},
    audience: {},
    maxUploadBytes: undefined,
    ...over,
  } as never);
}

beforeAll(() => {
  mockAxios.get.mockResolvedValue({ data: {} });
});

beforeEach(() => {
  vi.clearAllMocks();
  resetAppStores();
  settingsModalStore.reset();
  setCaps();
  mockAxios.get.mockResolvedValue({ data: {} });
  supportApi.listRequests.mockResolvedValue({ items: [], limit: 100, next_cursor: null });
  mockUserSettingsApi.getRecordingSettings.mockResolvedValue(RECORDING_SETTINGS);
});

afterEach(() => Object.assign(loaders, original));

async function open(section: Parameters<typeof settingsModalStore.open>[0]) {
  settingsModalStore.open(section);
  const view = render(SettingsModal);
  await waitFor(() => expect(view.container.querySelector('.settings-modal')).not.toBeNull());
  return view;
}

const stubFor = (key: string) => {
  loaders[key] = async () => ({ default: SectionEventStub });
};

describe('events from a section panel', () => {
  it('takes the pending-approval count the Users panel reports onto the nav badge', async () => {
    setUser('admin');
    stubFor('pendingApprovals');
    const { container } = await open('admin-users');
    await waitFor(() => {
      const badges = [...container.querySelectorAll('.settings-sidebar .nav-badge')];
      expect(badges.map((b) => b.textContent?.trim())).toContain('7');
    });
  });

  it('shows the confirmation a panel asks for and runs its callback on confirm', async () => {
    setUser('admin');
    stubFor('fileStatusSection');
    const { findByText, getByTestId } = await open('file-status');
    await fireEvent.click(await findByText('common.confirm'));
    await waitFor(() => expect(getByTestId('stub-confirmed').textContent).toBe('true'));
  });

  it('opens the processing details dialog the statistics panel asks for', async () => {
    setUser('admin');
    stubFor('statistics');
    const { findByText } = await open('system-statistics');
    expect(await findByText('settings.statistics.processingDetails')).toBeTruthy();
  });
});

describe('modal-owned state', () => {
  it('re-reads the support-access count when a request is decided elsewhere', async () => {
    setUser('user');
    setCaps({ tenancyMode: 'multi' });
    await open('recording');
    await waitFor(() => expect(supportApi.listRequests).toHaveBeenCalledTimes(1));
    window.dispatchEvent(new Event(SUPPORT_ACCESS_EVENT));
    await waitFor(() => expect(supportApi.listRequests).toHaveBeenCalledTimes(2));
  });

  it('falls back to the profile row when statistics are switched off for the deployment', async () => {
    setUser('user');
    setCaps({ capabilities: { 'system.hardware_stats': false } });
    const { container } = await open('system-statistics');
    await waitFor(() => {
      const active = container.querySelector('.settings-sidebar .nav-item.active');
      expect(active?.textContent).toContain('settings.profile');
    });
  });

  it('forgets the remembered pipeline overview once unsaved edits are saved elsewhere', async () => {
    setUser('user');
    await open('recording');
    settingsModalStore.setDirty('recording', true);
    await Promise.resolve();
    expect(sectionData.invalidate).not.toHaveBeenCalled();
    settingsModalStore.setDirty('recording', false);
    await waitFor(() =>
      expect(sectionData.invalidate).toHaveBeenCalledWith(SectionDataKey.pipeline)
    );
  });
});
