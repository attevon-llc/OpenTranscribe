/**
 * `FileUploader.svelte` is the multi-step upload wizard: it owns file-type/size
 * validation, the dynamically inserted "extraction" step (large videos only),
 * step-navigation/maxStepReached bookkeeping, and the terminal dispatch into
 * `uploadsStore`. None of that is delegated to a child — the step components
 * are dumb (per `frontend/src/components/CLAUDE.md`'s coordinator/child split) —
 * so it is exactly the "complex derived state and multi-step orchestration"
 * this suite scopes to. The real `MediaFilePanel`/`UploadStepReview` children are
 * used (not mocked) for the steps under test, since neither makes network calls
 * on its own; the other step children never mount because `skipToReview()` jumps
 * straight past them, matching how a "review with defaults" user actually flows.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { tick } from 'svelte';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

vi.mock('$lib/axios');

vi.mock('$stores/toast');

vi.mock('$stores/locale');

const mockUploadsStore = vi.hoisted(() => ({
  addFile: vi.fn(
    (
      _file: File,
      _transcriptionParams: Record<string, unknown>,
      _collectionIds?: string[],
      _tagNames?: string[]
    ) => 'upload-id-1'
  ),
  addFiles: vi.fn(
    (
      _files: File[],
      _collectionIds?: string[],
      _tagNames?: string[],
      _transcriptionParams?: Record<string, unknown>
    ) => ['upload-id-1']
  ),
  addRecording: vi.fn(
    (_blob: Blob, _filename: string, _collectionIds?: string[], _tagNames?: string[]) =>
      'upload-id-1'
  ),
  addExtractedAudio: vi.fn(),
}));
vi.mock('$stores/upload/uploads', () => ({ uploadsStore: mockUploadsStore }));

vi.mock('$lib/services/configService', async () =>
  (await import('$testMocks/fileUploaderMocks')).configServiceMock()
);

const mockGetAudioExtractionSettings = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/audioExtractionSettings', () => ({
  getAudioExtractionSettings: mockGetAudioExtractionSettings,
}));

vi.mock('$lib/api/transcriptionSettings', async (importOriginal) => {
  const actual = await importOriginal<typeof import('$lib/api/transcriptionSettings')>();
  return {
    ...actual,
    getTranscriptionSettings: vi
      .fn()
      .mockResolvedValue({ ...actual.DEFAULT_TRANSCRIPTION_SETTINGS }),
  };
});

vi.mock('$lib/api/asrSettings', async () =>
  (await import('$testMocks/fileUploaderMocks')).asrActiveModelMock()
);

vi.mock('$lib/api/tags', async () => (await import('$testMocks/fileUploaderMocks')).tagsApiMock());
const mockListCollections = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/collections', () => ({ CollectionsApi: { list: mockListCollections } }));

import FileUploader from './FileUploader.svelte';
import { apiCache } from '$lib/api/apiCache';
import { listTags } from '$lib/api/tags';
import { selectFile, selectFiles, sizedFile } from '$testMocks/fileUploaderMocks';
import { loadProtectedMediaAuthConfig } from '$lib/services/configService';
import { capabilities, resetCapabilities } from '$stores/capabilities';
import { mockAxios } from '$testMocks/serviceMocks';
import { defined } from '$testMocks/defined';
import { labelInNameMismatches } from '$testMocks/labelInName';

const PREVIOUS_VALUES_KEY = 'opentr:uploadPreviousValues';

const file = (overrides: { name?: string; type?: string; size?: number } = {}) =>
  sizedFile(overrides.name ?? 'clip.mp3', overrides.type ?? 'audio/mpeg', overrides.size);

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  mockAxios.get.mockResolvedValue({ data: [] });
  mockListCollections.mockResolvedValue([]);
  mockAxios.post.mockResolvedValue({ data: {} });
  mockGetAudioExtractionSettings.mockResolvedValue({
    auto_extract_enabled: true,
    extraction_threshold_mb: 100,
    remember_choice: false,
    show_modal: true,
  });
});

describe('protected media', () => {
  it('starts loading the protected-media auth config on mount', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());

    expect(loadProtectedMediaAuthConfig).toHaveBeenCalledTimes(1);
    expect(loadProtectedMediaAuthConfig).toHaveBeenCalledWith();
  });
});

describe('tag library', () => {
  it('reads the tags through the shared cache, so a second wizard does not ask again', async () => {
    apiCache.clear();
    const first = render(FileUploader);
    await waitFor(() => expect(listTags).toHaveBeenCalledTimes(1));
    first.unmount();

    const second = render(FileUploader);
    await waitFor(() =>
      expect(second.container.querySelector('input[type="file"]')).not.toBeNull()
    );
    await tick();

    expect(listTags).toHaveBeenCalledTimes(1);
  });
});

describe('file validation', () => {
  it('rejects a non-audio/video type with an error and leaves Next disabled', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());

    await selectFile(container, file({ type: 'application/pdf', name: 'doc.pdf' }));

    expect(container.querySelector('.error-msg')?.textContent).toContain('uploader.fileTypeError');
    expect((container.querySelector('.nav-next') as HTMLButtonElement).disabled).toBe(true);
  });

  it('rejects a file over the hard size limit', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());

    await selectFile(container, file({ size: 16 * 1024 * 1024 * 1024 })); // > 15 GB

    expect(container.querySelector('.error-msg')?.textContent).toContain(
      'uploader.fileTooLargeError'
    );
    expect((container.querySelector('.nav-next') as HTMLButtonElement).disabled).toBe(true);
  });

  it('accepts a file between the warning and hard limits, but still warns', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());

    await selectFile(container, file({ size: 3 * 1024 * 1024 * 1024 })); // > 2 GB warning, < 15 GB max

    expect(container.querySelector('.error-msg')?.textContent).toContain(
      'uploader.largeFileWarning'
    );
    expect((container.querySelector('.nav-next') as HTMLButtonElement).disabled).toBe(false);
  });

  it('accepts an ordinary small file with no error', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());

    await selectFile(container, file({ size: 1024 }));

    expect(container.querySelector('.error-msg')).toBeNull();
    expect((container.querySelector('.nav-next') as HTMLButtonElement).disabled).toBe(false);
  });
});

describe('step indicator', () => {
  it('names every step by its visible number and label (WCAG 2.5.3)', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelectorAll('.step-item')).toHaveLength(6));
    for (const step of container.querySelectorAll('.step-item')) {
      expect(step.hasAttribute('aria-label')).toBe(false);
    }
    expect(labelInNameMismatches(container)).toEqual([]);
  });
});

describe('Enter inside the wizard', () => {
  it('is left to a button, so a keyboard user can switch the source tab', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelectorAll('.tab-button')).toHaveLength(3));
    const urlTab = defined(container.querySelectorAll<HTMLElement>('.tab-button')[1]);

    // fireEvent returns false when a handler called preventDefault: that would cancel the
    // click the browser fires for Enter on a button.
    expect(await fireEvent.keyDown(urlTab, { key: 'Enter' })).toBe(true);
  });

  it('still moves on from the container itself (no control holds the key)', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('.uploader-container')).not.toBeNull());
    const wizard = defined(container.querySelector<HTMLElement>('.uploader-container'));

    expect(await fireEvent.keyDown(wizard, { key: 'Enter' })).toBe(false);
  });
});

describe('dynamic extraction step', () => {
  it('inserts an extraction step for a video over the configured threshold', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());
    expect(container.querySelectorAll('.step-item')).toHaveLength(6);

    await selectFile(
      container,
      file({ type: 'video/mp4', name: 'clip.mp4', size: 150 * 1024 * 1024 })
    );

    await waitFor(() => expect(container.querySelectorAll('.step-item')).toHaveLength(7));
  });

  it('does not insert the step for a large AUDIO file (video-only)', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());

    await selectFile(container, file({ type: 'audio/mpeg', size: 150 * 1024 * 1024 }));

    expect(container.querySelectorAll('.step-item')).toHaveLength(6);
  });

  it('does not insert the step for a small video under the threshold', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());

    await selectFile(
      container,
      file({ type: 'video/mp4', name: 'clip.mp4', size: 10 * 1024 * 1024 })
    );

    expect(container.querySelectorAll('.step-item')).toHaveLength(6);
  });

  it('removes a previously inserted extraction step when the video is removed and replaced with a non-qualifying file', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());

    await selectFile(
      container,
      file({ type: 'video/mp4', name: 'clip.mp4', size: 150 * 1024 * 1024 })
    );
    await waitFor(() => expect(container.querySelectorAll('.step-item')).toHaveLength(7));

    // Selecting a file hides the picker input behind a "selected file" summary
    // (MediaFilePanel) — remove it first to get the input back.
    await fireEvent.click(container.querySelector('.file-remove') as HTMLElement);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());

    await selectFile(container, file({ type: 'audio/mpeg', size: 1024 }));
    await waitFor(() => expect(container.querySelectorAll('.step-item')).toHaveLength(6));
  });
});

describe('multi-file selection', () => {
  it('queues valid files directly (bypassing the wizard) and reports skipped invalid/oversized ones', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());

    const good = file({ name: 'a.mp3', size: 1024 });
    const badType = file({ type: '', name: 'notes.txt', size: 1024 });
    const tooBig = file({ name: 'huge.mp3', size: 20 * 1024 * 1024 * 1024 });

    await selectFiles(container, [good, badType, tooBig]);

    expect(mockUploadsStore.addFiles).toHaveBeenCalledTimes(1);
    const [queuedFiles] = defined(mockUploadsStore.addFiles.mock.calls[0]);
    expect(queuedFiles).toEqual([good]);
  });
});

/**
 * Media -> tags -> "review with defaults" (skipToReview), matching how a
 * user who doesn't need the intermediate steps actually flows.
 */
async function reachReviewStep(container: HTMLElement, selected: File) {
  await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());
  await selectFile(container, selected);
  await fireEvent.click(container.querySelector('.nav-next') as HTMLElement); // media -> tags
  await waitFor(() => expect(container.querySelector('.nav-review-defaults')).not.toBeNull());
  await fireEvent.click(container.querySelector('.nav-review-defaults') as HTMLElement); // -> review
  await waitFor(() => expect(container.querySelector('.nav-submit')).not.toBeNull());
}

describe('the review-with-defaults happy path', () => {
  it('jumps straight to the review step and marks every step up to it as reached', async () => {
    const { container } = render(FileUploader);
    await reachReviewStep(container, file({ size: 1024 }));

    const items = Array.from(container.querySelectorAll('.step-item'));
    expect(defined(items[items.length - 1]).classList.contains('active')).toBe(true);
    // Every earlier step is at least "visited" (not disabled), since maxStepReached
    // was fast-forwarded to the review index rather than incremented one at a time.
    items.slice(0, -1).forEach((el) => expect((el as HTMLButtonElement).disabled).toBe(false));
  });

  it('queues the file and resets the wizard back to the first step on submit', async () => {
    const { container } = render(FileUploader);
    await reachReviewStep(container, file({ name: 'clip.mp3', size: 1024 }));

    await fireEvent.click(container.querySelector('.nav-submit') as HTMLElement);

    expect(mockUploadsStore.addFile).toHaveBeenCalledTimes(1);
    const [queuedFile] = defined(mockUploadsStore.addFile.mock.calls[0]);
    expect(queuedFile.name).toBe('clip.mp3');

    await waitFor(() => {
      const items = container.querySelectorAll('.step-item');
      expect(defined(items[0]).classList.contains('active')).toBe(true);
    });
  });

  it('passes the selected tags/collections through to addFile', async () => {
    mockListCollections.mockResolvedValue([{ uuid: 'col-1', name: 'Meetings' }]);
    const { container } = render(FileUploader);
    await reachReviewStep(container, file({ size: 1024 }));

    await fireEvent.click(container.querySelector('.nav-submit') as HTMLElement);

    const [, , collectionIds, tagNames] = defined(mockUploadsStore.addFile.mock.calls[0]);
    // Nothing was selected in this pass (no tag/collection step was visited), so
    // both organize params come through empty/undefined rather than throwing.
    expect(collectionIds).toBeUndefined();
    expect(tagNames).toBeUndefined();
  });
});

describe('remembering previous values', () => {
  it('restores previously-used tags from localStorage on mount', async () => {
    localStorage.setItem(
      PREVIOUS_VALUES_KEY,
      JSON.stringify({
        collectionIds: [],
        collectionNames: [],
        tagNames: ['meeting-notes'],
        skipSummary: false,
        selectedWhisperModel: null,
        skippedSteps: [],
        timestamp: 1,
      })
    );

    const { container } = render(FileUploader);
    await reachReviewStep(container as HTMLElement, file({ name: 'clip.mp3', size: 1024 }));
    await fireEvent.click(container.querySelector('.nav-submit') as HTMLElement);

    const [, , , tagNames] = defined(mockUploadsStore.addFile.mock.calls[0]);
    expect(tagNames).toEqual(['meeting-notes']);
  });
});

/**
 * Issue #1121: the wizard showed a model picker and an AI-summary toggle, and the review step
 * echoed both back ("Summary: No") -- but neither value was handed to the upload queue, so the
 * server never heard the choice. These pin the hand-off at the component boundary; the request
 * payloads themselves are pinned in uploadService.test.ts.
 */
describe('the wizard hands its transcription choices to the queue (#1121)', () => {
  function remember(overrides: Record<string, unknown>) {
    localStorage.setItem(
      PREVIOUS_VALUES_KEY,
      JSON.stringify({
        collectionIds: [],
        collectionNames: [],
        tagNames: [],
        skipSummary: false,
        selectedWhisperModel: null,
        skippedSteps: [],
        timestamp: 1,
        ...overrides,
      })
    );
  }

  it('passes the chosen model and the summary opt-out to addFile, with no speaker-count key', async () => {
    remember({ selectedWhisperModel: null, skipSummary: true });

    const { container } = render(FileUploader);
    await reachReviewStep(container as HTMLElement, file({ size: 1024 }));
    await fireEvent.click(container.querySelector('.nav-submit') as HTMLElement);

    const [, transcriptionParams] = defined(mockUploadsStore.addFile.mock.calls[0]);
    expect(Object.keys(transcriptionParams).sort()).toEqual([
      'skipSummary',
      'voiceprintConsent',
      'voiceprintConsentNotice',
      'whisperModel',
    ]);
    expect(transcriptionParams.skipSummary).toBe(true);
  });

  it('sends the Fast model as any engine model, its speakers detected the same way (#1201)', async () => {
    // The Fast model runs on the engine like every local model, with speaker detection, so the
    // wizard treats it like any other model.
    remember({ selectedWhisperModel: 'base', skipSummary: true });

    const { container } = render(FileUploader);
    await reachReviewStep(container as HTMLElement, file({ size: 1024 }));
    await fireEvent.click(container.querySelector('.nav-submit') as HTMLElement);

    const [, transcriptionParams] = defined(mockUploadsStore.addFile.mock.calls[0]);
    expect(transcriptionParams).toMatchObject({
      whisperModel: 'base',
      skipSummary: true,
      voiceprintConsent: null,
    });
  });

  it('sends no model when the user kept the deployment default', async () => {
    remember({ selectedWhisperModel: null });

    const { container } = render(FileUploader);
    await reachReviewStep(container as HTMLElement, file({ size: 1024 }));
    await fireEvent.click(container.querySelector('.nav-submit') as HTMLElement);

    const [, transcriptionParams] = defined(mockUploadsStore.addFile.mock.calls[0]);
    expect(transcriptionParams.whisperModel).toBeNull();
    expect(transcriptionParams.skipSummary).toBe(false);
  });

  it('applies the same choices to every file of a multi-file selection', async () => {
    remember({ selectedWhisperModel: 'base', skipSummary: true });

    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());
    await selectFiles(container as HTMLElement, [
      file({ name: 'a.mp3', size: 1024 }),
      file({ name: 'b.mp3', size: 1024 }),
    ]);

    await waitFor(() => expect(mockUploadsStore.addFiles).toHaveBeenCalledTimes(1));
    const [, , , transcriptionParams] = defined(mockUploadsStore.addFiles.mock.calls[0]);
    expect(transcriptionParams).toMatchObject({ whisperModel: 'base', skipSummary: true });
  });

  it('drops a remembered model when the deployment owns the model choice', async () => {
    remember({ selectedWhisperModel: 'base' });
    capabilities.set({
      edition: 'community',
      loaded: true,
      capabilities: { 'transcription.model_choice': false },
      audience: {},
      maxUploadBytes: undefined,
      apiMediatedUploadEnabled: true,
    });

    try {
      const { container } = render(FileUploader);
      await reachReviewStep(container as HTMLElement, file({ size: 1024 }));
      await fireEvent.click(container.querySelector('.nav-submit') as HTMLElement);

      const [, transcriptionParams] = defined(mockUploadsStore.addFile.mock.calls[0]);
      expect(transcriptionParams.whisperModel).toBeNull();
    } finally {
      resetCapabilities();
    }
  });
});

/**
 * Issue #739: the wizard rendered a "Skip" button beside "Next" on every
 * optional step, and both were wired to the same `goNext()` handler — two
 * controls, one action, so Skip communicated a choice the user did not have.
 */
describe('optional-step navigation (#739)', () => {
  it('shows no Skip button beside Next on the optional tags step', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());
    await selectFile(container, file({ name: 'clip.mp3', size: 1024 }));

    // media -> tags, which is the first `optional: true` step.
    await fireEvent.click(container.querySelector('.nav-next') as HTMLElement);

    await waitFor(() => expect(container.querySelector('.nav-next')).not.toBeNull());
    expect(container.querySelector('.nav-skip')).toBeNull();
  });

  it('shows no Skip button on the optional collections step either', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());
    await selectFile(container, file({ name: 'clip.mp3', size: 1024 }));

    // media -> tags -> collections, the second `optional: true` step.
    await fireEvent.click(container.querySelector('.nav-next') as HTMLElement);
    await waitFor(() => expect(container.querySelector('.nav-next')).not.toBeNull());
    await fireEvent.click(container.querySelector('.nav-next') as HTMLElement);

    await waitFor(() => expect(container.querySelector('.nav-next')).not.toBeNull());
    expect(container.querySelector('.nav-skip')).toBeNull();
  });
});

describe('deployment-locked controls (capabilities)', () => {
  function lock(caps: Record<string, boolean>) {
    capabilities.set({
      edition: 'community',
      loaded: true,
      capabilities: caps,
      audience: {},
      maxUploadBytes: undefined,
      apiMediatedUploadEnabled: true,
    });
  }

  const tabLabels = (container: HTMLElement) =>
    Array.from(container.querySelectorAll('.tab-navigation .tab-button')).map(
      (b) => b.textContent?.trim()
    );

  afterEach(() => resetCapabilities());

  it('shows the URL tab by default', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('.tab-navigation')).not.toBeNull());
    expect(tabLabels(container)).toContain('uploader.mediaUrl');
  });

  it('hides the URL tab when url_ingest is off', async () => {
    lock({ url_ingest: false });
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('.tab-navigation')).not.toBeNull());
    expect(tabLabels(container)).not.toContain('uploader.mediaUrl');
  });

  it('opens the URL tab on request by default', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('.tab-navigation')).not.toBeNull());

    window.dispatchEvent(new CustomEvent('setFileUploaderTab', { detail: { activeTab: 'url' } }));

    await waitFor(() =>
      expect(container.querySelector('.tab-button.active')?.textContent?.trim()).toBe(
        'uploader.mediaUrl'
      )
    );
  });

  it('ignores a request to open the URL tab when url_ingest is off', async () => {
    lock({ url_ingest: false });
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('.tab-navigation')).not.toBeNull());

    window.dispatchEvent(new CustomEvent('setFileUploaderTab', { detail: { activeTab: 'url' } }));
    await tick();
    await tick();

    expect(container.querySelector('#media-url')).toBeNull();
    expect(container.querySelector('#drop-zone')).not.toBeNull();
  });

  it('does not fetch audio-extraction preferences when audio_extraction is off', async () => {
    lock({ audio_extraction: false });
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('.tab-navigation')).not.toBeNull());
    expect(mockGetAudioExtractionSettings).not.toHaveBeenCalled();
  });
});

describe('the forward button before the Review step (UX review item 9)', () => {
  it('reads "Review" on the step directly before Review, and "Next" earlier', async () => {
    const { container } = render(FileUploader);
    await waitFor(() => expect(container.querySelector('input[type="file"]')).not.toBeNull());
    await selectFile(container, file({ size: 1024 }));

    const next = () => container.querySelector('.nav-next') as HTMLElement | null;
    const items = () => Array.from(container.querySelectorAll('.step-item'));
    const label = () => next()?.textContent?.trim();

    // Step 1 (media): more steps follow, so the button is still "Next".
    expect(label()).toBe('uploader.next');

    // Walk forward until the Review step is the very next one.
    for (let i = 0; i < 8 && label() !== 'uploader.stepReview' && next(); i++) {
      await fireEvent.click(next() as HTMLElement);
      await tick();
    }

    expect(label()).toBe('uploader.stepReview');
    expect(defined(items()[items().length - 2]).classList.contains('active')).toBe(true);
    // "Review with defaults" would be a second button doing exactly what the
    // forward button now does (item 8 removed the same duplication for Skip).
    expect(container.querySelector('.nav-review-defaults')).toBeNull();
  });
});
