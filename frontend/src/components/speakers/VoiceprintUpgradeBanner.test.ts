import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

const api = vi.hoisted(() => ({ getUpgradeBanner: vi.fn() }));
vi.mock('$lib/api/voiceprintUpgrade', () => api);

import VoiceprintUpgradeBanner from './VoiceprintUpgradeBanner.svelte';

const RUNNING = { state: 'running', percent: 42, my_open_reviews: 3, show: true };

beforeEach(() => {
  vi.clearAllMocks();
  sessionStorage.clear();
});

describe('VoiceprintUpgradeBanner', () => {
  it('is hidden when the API says state none', async () => {
    api.getUpgradeBanner.mockResolvedValue({
      state: 'none',
      percent: 0,
      my_open_reviews: 0,
      show: false,
    });
    render(VoiceprintUpgradeBanner);
    await waitFor(() => expect(api.getUpgradeBanner).toHaveBeenCalled());
    expect(screen.queryByTestId('voiceprint-upgrade-banner')).toBeNull();
  });

  it('shows the API percent and the review count that links to the queue', async () => {
    api.getUpgradeBanner.mockResolvedValue(RUNNING);
    render(VoiceprintUpgradeBanner);
    const banner = await screen.findByTestId('voiceprint-upgrade-banner');
    expect(banner.textContent).toContain('42%');
    expect(banner.textContent).toContain('Speakers needing your review: 3');
    expect(screen.getByRole('link').getAttribute('href')).toBe('/speakers?tab=inbox');
  });

  it('dismiss hides it and persists for the session', async () => {
    api.getUpgradeBanner.mockResolvedValue(RUNNING);
    const first = render(VoiceprintUpgradeBanner);
    await fireEvent.click(await screen.findByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByTestId('voiceprint-upgrade-banner')).toBeNull();
    first.unmount();
    render(VoiceprintUpgradeBanner);
    await waitFor(() => expect(api.getUpgradeBanner).toHaveBeenCalledTimes(2));
    expect(screen.queryByTestId('voiceprint-upgrade-banner')).toBeNull();
  });

  it('refreshes on the realtime frame', async () => {
    api.getUpgradeBanner
      .mockResolvedValueOnce(RUNNING)
      .mockResolvedValue({ ...RUNNING, percent: 77 });
    render(VoiceprintUpgradeBanner);
    await screen.findByTestId('voiceprint-upgrade-banner');
    window.dispatchEvent(new CustomEvent('voiceprint-upgrade-update', { detail: {} }));
    await waitFor(() =>
      expect(screen.getByTestId('voiceprint-upgrade-banner').textContent).toContain('77%')
    );
  });
});
