/**
 * Pins what `SettingsModal` renders today (sidebar for each tier, mobile picker, the inline
 * recording form, the locked-section pane and the dirty marker) so splitting it into parts
 * cannot change the output. The snapshots hold the normalised DOM (see `pinHtml`); behaviour is
 * `SettingsModal.test.ts`. Lazily loaded panels are out of scope: only inline markup is pinned.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const mocks = await vi.hoisted(() => import('$testMocks/settingsModalMocks'));
vi.mock('$lib/axios', () => mocks.axiosModule());
vi.mock('$stores/auth/auth', () => mocks.authUserMock());
vi.mock('$stores/toast');
vi.mock('$stores/locale');
vi.mock('$lib/api/userSettings', () => mocks.userSettingsModule());

const mockUserApprovalsApi = vi.hoisted(() => ({ list: vi.fn() }));
vi.mock('$lib/api/userApprovals', () => ({
  UserApprovalsApi: mockUserApprovalsApi,
  isAlreadyDecided: () => false,
}));

const mockWarmup = vi.hoisted(() => ({ cancel: vi.fn() }));
vi.mock('$lib/settings/sectionLoaders', async (importOriginal) => {
  const actual = await importOriginal<typeof import('$lib/settings/sectionLoaders')>();
  return { ...actual, startIdlePrefetch: vi.fn(() => mockWarmup.cancel) };
});

import SettingsModal from './SettingsModal.svelte';
import { user as mockUser } from '$stores/auth/auth';
import { settingsModalStore, type SettingsSection } from '$stores/settingsModalStore';
import { RECORDING_SETTINGS, mockAxios, mockUserSettingsApi } from '$testMocks/settingsModalMocks';
import { resetSettingsModalState } from '$testMocks/settingsModalState';
import { afterNavigateCallbacks } from '$testMocks/app-navigation';
import { pinHtml } from '$testMocks/domPin';

function setUser(role: 'user' | 'admin' | 'super_admin') {
  (mockUser as unknown as { set: (value: { role: string }) => void }).set({ role });
}

beforeEach(() => {
  resetSettingsModalState();
  afterNavigateCallbacks.length = 0;
  mockAxios.get.mockResolvedValue({ data: {} });
  mockAxios.post.mockResolvedValue({ data: {} });
  mockUserSettingsApi.getRecordingSettings.mockResolvedValue(RECORDING_SETTINGS);
  mockUserApprovalsApi.list.mockResolvedValue({ items: [], limit: 200, next_cursor: null });
});

async function open(role: 'user' | 'admin' | 'super_admin', section: SettingsSection) {
  setUser(role);
  settingsModalStore.open(section);
  const view = render(SettingsModal);
  await waitFor(() =>
    expect(
      view.container.querySelector(
        '.settings-content .section-title, .settings-content .empty-state'
      )
    ).not.toBeNull()
  );
  await waitFor(() => expect(mockUserSettingsApi.getRecordingSettings).toHaveBeenCalled());
  return view;
}

describe('render pin', () => {
  it.each(['user', 'admin', 'super_admin'] as const)(
    'the sidebar, mobile picker and recording form for a %s',
    async (role) => {
      const { container } = await open(role, 'recording');
      expect(pinHtml(container)).toMatchSnapshot();
    }
  );

  it('the locked-section pane for a plain user on an admin section', async () => {
    const { container } = await open('user', 'authentication');
    expect(pinHtml(container)).toMatchSnapshot();
  });

  it('the dirty marker after editing the recording form', async () => {
    const { container } = await open('user', 'recording');
    await fireEvent.input(container.querySelector('#maxRecordingDuration') as HTMLInputElement, {
      target: { value: '60' },
    });
    expect(pinHtml(container)).toMatchSnapshot();
  });

  it('the unsaved-changes confirmation on close', async () => {
    const { container } = await open('user', 'recording');
    await fireEvent.input(container.querySelector('#maxRecordingDuration') as HTMLInputElement, {
      target: { value: '60' },
    });
    await fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(document.querySelector('.modal-backdrop')).not.toBeNull());
    expect(pinHtml(document.body)).toMatchSnapshot();
  });
});
