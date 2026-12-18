/**
 * The reprocess dialog has no speaker-count input: speakers are always detected automatically,
 * so the request body carries the stages (and the model/track/language) and nothing about a count.
 *
 * Asserted at the boundary: the inputs the dialog shows, and the request body it posts.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const mockAxios = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('$lib/axios', () => ({ default: mockAxios, isRequestCancelled: () => false }));
vi.mock('$lib/axios', () => ({ default: mockAxios, isRequestCancelled: () => false }));

vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);
vi.mock('$stores/app/toast', () => ({
  toastStore: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);

vi.mock('$stores/app/llmStatus', async () => {
  const { readable } = await import('svelte/store');
  return {
    isLLMAvailable: readable(false),
    llmStatusStore: { initialize: vi.fn() },
  };
});

vi.mock('$lib/api/asrSettings', () => ({
  ASRSettingsApi: {
    getStatus: vi.fn().mockResolvedValue({ is_cloud_provider: false, active_provider: 'local' }),
    getActiveLocalModel: vi.fn().mockResolvedValue({ active_model: 'large-v3-turbo' }),
    getProviderDisplayName: (p: string) => p,
  },
}));

const mockGetSettings = vi.hoisted(() => vi.fn());
const mockGetDefaults = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/transcriptionSettings', async (importOriginal) => {
  const actual = await importOriginal<typeof import('$lib/api/transcriptionSettings')>();
  return {
    ...actual,
    getTranscriptionSettings: mockGetSettings,
    getTranscriptionSystemDefaults: mockGetDefaults,
  };
});

import SelectiveReprocessModal from './SelectiveReprocessModal.svelte';
import { DEFAULT_TRANSCRIPTION_SETTINGS } from '$lib/api/transcriptionSettings';
import { ASRSettingsApi } from '$lib/api/asrSettings';

const FILE = {
  uuid: 'file-1',
  status: 'completed',
  total_segments: 10,
  transcript_segments: [{}],
};

async function openOnSettingsStep(stage: 'transcription' | 'rediarize') {
  const view = render(SelectiveReprocessModal, { props: { showModal: true, file: FILE } });
  const boxes = () => Array.from(document.querySelectorAll<HTMLInputElement>('.stage-checkbox'));
  await waitFor(() => expect(boxes().length).toBeGreaterThan(0));
  const index = stage === 'transcription' ? 0 : 1;
  await waitFor(() => expect(boxes()[index].disabled).toBe(false));
  await fireEvent.click(boxes()[index]);
  await fireEvent.click(document.querySelector('.btn-primary') as HTMLElement); // -> settings
  await waitFor(() => expect(document.querySelector('.v4-info-card')).not.toBeNull());
  return view;
}

async function submit() {
  await fireEvent.click(document.querySelector('.btn-primary') as HTMLElement); // -> review
  await waitFor(() => expect(document.querySelector('.btn-primary')).not.toBeNull());
  await fireEvent.click(document.querySelector('.btn-primary') as HTMLElement); // -> submit
  await waitFor(() => expect(mockAxios.post).toHaveBeenCalled());
  return mockAxios.post.mock.calls[0][1] as Record<string, unknown>;
}

beforeEach(() => {
  vi.clearAllMocks();
  mockAxios.post.mockResolvedValue({ data: {} });
  mockAxios.get.mockResolvedValue({ data: {} });
  mockGetDefaults.mockResolvedValue({});
  mockGetSettings.mockResolvedValue({ ...DEFAULT_TRANSCRIPTION_SETTINGS });
});

describe('SelectiveReprocessModal request', () => {
  it('shows no speaker-count input for a re-diarize and sends only its stage', async () => {
    await openOnSettingsStep('rediarize');
    expect(document.querySelectorAll('input[type="number"]')).toHaveLength(0);

    const body = await submit();
    expect(body).toEqual({ stages: ['rediarize'] });
  });

  it('sends no speaker-count key for a full transcription re-run', async () => {
    await openOnSettingsStep('transcription');
    expect(document.querySelectorAll('input[type="number"]')).toHaveLength(0);

    const body = await submit();
    expect(body.stages).toEqual(['transcription']);
    expect(Object.keys(body).filter((k) => /speakers/i.test(k))).toEqual([]);
  });

  it('still opens when the saved settings cannot be loaded', async () => {
    mockGetSettings.mockRejectedValue(new Error('offline'));
    await openOnSettingsStep('rediarize');

    const body = await submit();
    expect(body).toEqual({ stages: ['rediarize'] });
  });
});

describe('SelectiveReprocessModal with a cloud ASR provider active', () => {
  // The backend re-detects speakers with the user's CURRENT speaker-detection choice whatever
  // transcribed the file (a lite deployment refuses engine-needing choices before clearing).
  beforeEach(() => {
    vi.mocked(ASRSettingsApi.getStatus).mockResolvedValueOnce({
      is_cloud_provider: true,
      active_provider: 'deepgram',
      active_model: 'nova-3',
    } as never);
  });

  it('still offers Re-diarize Only, enabled', async () => {
    render(SelectiveReprocessModal, { props: { showModal: true, file: FILE } });
    const boxes = () => Array.from(document.querySelectorAll<HTMLInputElement>('.stage-checkbox'));
    await waitFor(() => expect(boxes().length).toBeGreaterThan(1));
    await waitFor(() => expect(ASRSettingsApi.getStatus).toHaveBeenCalled());
    await waitFor(() => expect(boxes()[1].disabled).toBe(false));
    expect(document.body.textContent).not.toContain('reprocess.rediarizeCloudDisabled');
  });

  it('sends the re-diarize request with no speaker-count key', async () => {
    await openOnSettingsStep('rediarize');

    const body = await submit();
    expect(body).toEqual({ stages: ['rediarize'] });
  });
});
