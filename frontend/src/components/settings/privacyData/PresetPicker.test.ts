/**
 * Presets (issue #1132): the person sees the server's diff first, applying sends that diff's
 * digest back, and a 409 (a setting moved since the preview) reloads the diff instead of
 * applying a stale one.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);
const api = vi.hoisted(() => ({ listPresets: vi.fn(), applyPreset: vi.fn() }));
vi.mock('$lib/api/privacy', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/privacy')>()),
  PrivacyApi: api,
}));

import PresetPicker from './PresetPicker.svelte';
import { toastStore as toast } from '$stores/app/toast';

const preset = (name: string, digest: string, diff: unknown[] = []) => ({
  name,
  values: {},
  diff,
  skipped: [],
  recommendations: [{ key: 'privacy.chat_retention_days', value: 365, section_id: 'chat' }],
  diff_sha256: digest,
});
const ROW = { key: 'privacy.profile_consent_required', current: false, preset: true };
const policy = (over: Record<string, unknown> = {}) => ({ preset: null, ...over }) as never;

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

describe('PresetPicker', () => {
  it('shows the diff before anything is written and applies the digest it showed', async () => {
    api.listPresets.mockResolvedValue([
      preset('self_hosted_default', 'a'.repeat(64)),
      preset('eu_strict', 'b'.repeat(64), [ROW]),
    ]);
    api.applyPreset.mockResolvedValue({ changes: [ROW], policy: {} });
    render(PresetPicker, { policy: policy() });

    await fireEvent.click(await screen.findByTestId('preset-preview-eu_strict'));
    expect(await screen.findByTestId('preset-diff')).toHaveTextContent(
      'privacy.profile_consent_required'
    );
    expect(screen.getByTestId('preset-recommendations')).toHaveTextContent('chat_retention_days');
    expect(api.applyPreset).not.toHaveBeenCalled();

    await fireEvent.click(screen.getByTestId('preset-apply'));
    await waitFor(() => expect(api.applyPreset).toHaveBeenCalledWith('eu_strict', 'b'.repeat(64)));
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    // The list is read again so the cards show the preset as applied.
    expect(api.listPresets).toHaveBeenCalledTimes(2);
  });

  it('cannot apply a preset that would change nothing', async () => {
    api.listPresets.mockResolvedValue([preset('self_hosted_default', 'a'.repeat(64))]);
    render(PresetPicker, { policy: policy() });
    await fireEvent.click(await screen.findByTestId('preset-preview-self_hosted_default'));
    expect(await screen.findByTestId('preset-apply')).toBeDisabled();
  });

  it('reloads the diff when a setting moved since the preview', async () => {
    api.listPresets
      .mockResolvedValueOnce([preset('eu_strict', 'b'.repeat(64), [ROW])])
      .mockResolvedValueOnce([
        preset('eu_strict', 'c'.repeat(64), [
          ROW,
          { ...ROW, key: 'privacy.profile_sharing_consent_required' },
        ]),
      ]);
    api.applyPreset.mockRejectedValue({
      response: { status: 409, data: { detail: { code: 'preset_diff_changed' } } },
    });
    render(PresetPicker, { policy: policy() });
    await fireEvent.click(await screen.findByTestId('preset-preview-eu_strict'));
    await fireEvent.click(await screen.findByTestId('preset-apply'));
    expect(await screen.findByText('privacyData.error.presetChanged')).toBeInTheDocument();
    expect(api.listPresets).toHaveBeenCalledTimes(2);
    // The next apply carries the NEW digest.
    api.applyPreset.mockResolvedValue({ changes: [], policy: {} });
    await fireEvent.click(screen.getByTestId('preset-apply'));
    await waitFor(() =>
      expect(api.applyPreset).toHaveBeenLastCalledWith('eu_strict', 'c'.repeat(64))
    );
  });

  it('marks the preset applied and says when it was changed since', async () => {
    api.listPresets.mockResolvedValue([preset('us_biometric', 'd'.repeat(64))]);
    render(PresetPicker, {
      policy: policy({
        preset: { name: 'us_biometric', applied_at: 'x', changed_since_applied: true },
      }),
    });
    expect(await screen.findByText('privacyData.preset.changedSince')).toBeInTheDocument();
  });
});
