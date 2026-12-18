/**
 * The remote-LLM PII floor switch (v0.10.0 decision D1). The admin sees the stored value
 * (on by default), and turning it off sends that value with the rest of the policy.
 * Also the re-scan button: the server refuses a second run while one holds its lease.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

const api = vi.hoisted(() => ({
  getRedactionPolicy: vi.fn(),
  updateRedactionPolicy: vi.fn(),
  triggerRedactionReindex: vi.fn(),
}));
vi.mock('$lib/api/redactionSettings', () => api);
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn() }));
vi.mock('$stores/app/toast', () => ({ toastStore: toast }));

import RedactionPolicySettings from './RedactionPolicySettings.svelte';

const policy = (over: Record<string, unknown> = {}) => ({
  force_pii: false,
  force_pii_entities: [],
  force_toxicity: false,
  force_toxicity_threshold: 0.5,
  force_profanity: false,
  force_custom_words: [],
  force_export_redacted: false,
  force_redact_before_llm: false,
  force_mask_audio: false,
  mask_pii_for_remote_llm: true,
  pii_use_gliner: false,
  ...over,
});

const floorSwitch = () =>
  screen.getByLabelText(
    'Mask personal information before remote LLM providers'
  ) as HTMLInputElement;

describe('RedactionPolicySettings: remote-LLM PII floor', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('shows the floor on when the server says so', async () => {
    api.getRedactionPolicy.mockResolvedValue(policy());
    render(RedactionPolicySettings);
    await waitFor(() => expect(floorSwitch().checked).toBe(true));
  });

  it('sends the floor switched off when the admin saves', async () => {
    api.getRedactionPolicy.mockResolvedValue(policy());
    api.updateRedactionPolicy.mockResolvedValue(policy({ mask_pii_for_remote_llm: false }));
    render(RedactionPolicySettings);
    await waitFor(() => expect(floorSwitch().checked).toBe(true));

    await fireEvent.click(floorSwitch());
    await fireEvent.click(screen.getByRole('button', { name: 'Save policy' }));

    await waitFor(() => expect(api.updateRedactionPolicy).toHaveBeenCalledTimes(1));
    expect(api.updateRedactionPolicy).toHaveBeenCalledWith(
      expect.objectContaining({ mask_pii_for_remote_llm: false })
    );
  });
});

describe('RedactionPolicySettings: re-scan all files', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.getRedactionPolicy.mockResolvedValue(policy());
  });

  const rescan = async () => {
    render(RedactionPolicySettings);
    await fireEvent.click(await screen.findByRole('button', { name: 'Re-scan all files' }));
    await waitFor(() => expect(api.triggerRedactionReindex).toHaveBeenCalledTimes(1));
  };

  it('says the re-scan is queued when the server started one', async () => {
    api.triggerRedactionReindex.mockResolvedValue({ status: 'dispatched' });
    await rescan();
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Re-scan queued'));
    expect(toast.info).not.toHaveBeenCalled();
  });

  it('says a re-scan is already running when the server refused a second one', async () => {
    api.triggerRedactionReindex.mockResolvedValue({ status: 'already_running' });
    await rescan();
    await waitFor(() => expect(toast.info).toHaveBeenCalledWith('A re-scan is already running'));
    expect(toast.success).not.toHaveBeenCalled();
  });
});
