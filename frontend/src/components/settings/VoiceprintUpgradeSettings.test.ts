/**
 * The "Voiceprint upgrade" tab: a locked (admin) view makes no request; a super admin sees the
 * API's percent / ETA strings as sent, and its buttons call the matching endpoints.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());
vi.mock('$stores/app/toast', async () => (await import('$testMocks/toastMocks')).toastStoreMock());

const api = vi.hoisted(() => ({
  getUpgradeStatus: vi.fn(),
  pauseUpgrade: vi.fn(),
  resumeUpgrade: vi.fn(),
  stopUpgrade: vi.fn(),
  setUpgradeThrottle: vi.fn(),
  UPGRADE_EXPORT_URLS: { skipped: '/api/x?kind=skipped', review: '/api/x?kind=review' },
}));
vi.mock('$lib/api/voiceprintUpgrade', () => api);

import VoiceprintUpgradeSettings from './VoiceprintUpgradeSettings.svelte';

const STATUS = {
  state: 'running',
  phase: 'embed_1',
  phases: [
    { phase: 1, done: 5, total: 10, percent: 50 },
    { phase: 2, done: 0, total: 20, percent: 0 },
  ],
  percent: 17,
  rate_per_min: 3.5,
  rate_display: '3.5',
  eta_s: 700,
  eta_display: 'ETA-FROM-API',
  throttle_pct: 60,
  counts: { total: 30, done: 5, skipped_media_missing: 2, review: 1 },
  pause_reason: null,
  legacy_kind: 'v3',
  engine_fingerprint: { model: 'community-1' },
  started_at: '2026-12-05T10:00:00Z',
  finished_at: null,
  can_operate: true,
  available_actions: ['pause', 'stop'],
};

const requests = [
  api.getUpgradeStatus,
  api.pauseUpgrade,
  api.resumeUpgrade,
  api.stopUpgrade,
  api.setUpgradeThrottle,
];

beforeEach(() => {
  vi.clearAllMocks();
  api.getUpgradeStatus.mockResolvedValue(STATUS);
  api.pauseUpgrade.mockResolvedValue({
    ...STATUS,
    state: 'paused',
    available_actions: ['resume', 'stop'],
  });
  api.resumeUpgrade.mockResolvedValue(STATUS);
  api.stopUpgrade.mockResolvedValue({ ...STATUS, state: 'stopped', available_actions: ['resume'] });
  api.setUpgradeThrottle.mockResolvedValue({ ...STATUS, throttle_pct: 80 });
});

describe('VoiceprintUpgradeSettings', () => {
  it('locked: explains the requirement and makes no request, even on a realtime frame', async () => {
    render(VoiceprintUpgradeSettings, { props: { locked: true } });
    expect(await screen.findByTestId('voiceprint-upgrade-locked')).toBeVisible();
    window.dispatchEvent(new CustomEvent('voiceprint-upgrade-update', { detail: {} }));
    for (const request of requests) expect(request).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: 'Pause' })).toBeNull();
  });

  it('renders the API percent, rate and ETA strings without computing them', async () => {
    render(VoiceprintUpgradeSettings, { props: { locked: false } });
    expect(await screen.findByText(/ETA-FROM-API/)).toBeVisible();
    expect(screen.getByTestId('voiceprint-upgrade-percent').textContent).toBe('17%');
    expect(screen.getByText(/3\.5 voices per minute/)).toBeVisible();
  });

  it('pause then resume call their endpoints; only the offered buttons show', async () => {
    render(VoiceprintUpgradeSettings, { props: { locked: false } });
    await screen.findByText(/ETA-FROM-API/);
    expect(screen.queryByRole('button', { name: 'Resume' })).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: 'Pause' }));
    await waitFor(() => expect(api.pauseUpgrade).toHaveBeenCalledTimes(1));
    await fireEvent.click(await screen.findByRole('button', { name: 'Resume' }));
    await waitFor(() => expect(api.resumeUpgrade).toHaveBeenCalledTimes(1));
  });

  it('stop calls its endpoint', async () => {
    render(VoiceprintUpgradeSettings, { props: { locked: false } });
    await fireEvent.click(await screen.findByRole('button', { name: 'Stop' }));
    await waitFor(() => expect(api.stopUpgrade).toHaveBeenCalledTimes(1));
  });

  it('the throttle slider sends the chosen percentage', async () => {
    render(VoiceprintUpgradeSettings, { props: { locked: false } });
    const slider = await screen.findByRole('slider');
    await fireEvent.input(slider, { target: { value: '80' } });
    await fireEvent.change(slider, { target: { value: '80' } });
    await waitFor(() => expect(api.setUpgradeThrottle).toHaveBeenCalledWith(80));
  });

  it('an admin-readable status without can_operate shows no controls', async () => {
    api.getUpgradeStatus.mockResolvedValue({
      ...STATUS,
      can_operate: false,
      available_actions: [],
    });
    render(VoiceprintUpgradeSettings, { props: { locked: false } });
    await screen.findByText(/ETA-FROM-API/);
    expect(screen.queryByRole('button', { name: 'Pause' })).toBeNull();
    expect(screen.queryByRole('slider')).toBeNull();
  });

  it('refetches when the realtime frame arrives', async () => {
    render(VoiceprintUpgradeSettings, { props: { locked: false } });
    await screen.findByText(/ETA-FROM-API/);
    window.dispatchEvent(new CustomEvent('voiceprint-upgrade-update', { detail: {} }));
    await waitFor(() => expect(api.getUpgradeStatus).toHaveBeenCalledTimes(2));
  });
});
