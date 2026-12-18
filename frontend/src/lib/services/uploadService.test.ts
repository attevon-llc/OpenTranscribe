/**
 * `uploadService` is the queue singleton that owns the whole upload orchestration flow:
 * presigned-PUT-first with a legacy-POST fallback, multipart delegation, retry/backoff,
 * and the localStorage persistence that survives a reload. These tests focus on the
 * control-flow decisions that are easy to get subtly wrong and expensive when they are:
 * which errors are allowed to fall back to the legacy path (a stall must NOT, or the
 * fallback re-sends a body through the same congested connection), whether a multipart
 * session survives a retry (losing it means re-uploading gigabytes from zero), and
 * whether an abandoned multipart upload is actually released (billed storage otherwise).
 *
 * `multipartUploader` and `stallWatchdog` are mocked here — they have their own test
 * files — so these tests isolate the orchestration this module is responsible for.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

const mockAxiosInstance = vi.hoisted(() => ({
  post: vi.fn(),
  delete: vi.fn(),
}));

const mockAxiosDefault = vi.hoisted(() => ({
  put: vi.fn(),
  isCancel: vi.fn((err: unknown) => !!(err && (err as { __CANCEL__?: boolean }).__CANCEL__)),
  CancelToken: { source: vi.fn(() => ({ token: 'cancel-token', cancel: vi.fn() })) },
}));

const mockFingerprintFile = vi.hoisted(() => vi.fn());
const mockUploadInParts = vi.hoisted(() => vi.fn());
const mockCreateStallWatchdog = vi.hoisted(() =>
  vi.fn(() => ({
    signal: undefined,
    stalled: false,
    notifyProgress: vi.fn(),
    dispose: vi.fn(),
  }))
);
const mockToast = vi.hoisted(() => ({
  success: vi.fn(),
  warning: vi.fn(),
  error: vi.fn(),
}));

// Not `importActual`: the real `$lib/axios` module calls `axios.create(...)` at import
// time, and `axios` itself is mocked below (without `.create`) — importing the real
// module would crash on evaluation. `uploadService` only ever uses the default export.
vi.mock('$lib/axios', () => ({ default: mockAxiosInstance }));

vi.mock('axios', () => ({ default: mockAxiosDefault }));

vi.mock('$stores/app/toast', () => ({ toastStore: mockToast }));

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

vi.mock('$lib/services/fileFingerprint', () => ({ fingerprintFile: mockFingerprintFile }));
vi.mock('$lib/services/multipartUploader', () => ({ uploadInParts: mockUploadInParts }));
vi.mock('$lib/services/stallWatchdog', () => ({
  createStallWatchdog: mockCreateStallWatchdog,
  DEFAULT_STALL_TIMEOUT_MS: 30000,
}));

import { uploadService } from './uploadService';
import { capabilities } from '$stores/app/capabilities';

function prepared(overrides: Record<string, unknown> = {}) {
  return {
    data: {
      file_id: 'file-uuid-1',
      is_duplicate: false,
      task_id: 'task-1',
      upload_url: 'https://minio/presigned',
      upload_method: 'PUT',
      ...overrides,
    },
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  uploadService.reset();
  mockCreateStallWatchdog.mockReturnValue({
    signal: undefined,
    stalled: false,
    notifyProgress: vi.fn(),
    dispose: vi.fn(),
  });
  mockAxiosInstance.post.mockResolvedValue({ data: {} });
  mockAxiosInstance.delete.mockResolvedValue({ data: {} });
  mockAxiosDefault.put.mockResolvedValue({ headers: {}, data: {} });
});

afterEach(() => {
  uploadService.reset();
});

describe('queueing', () => {
  it('assigns a shared batch id only when 2+ files are added together', () => {
    const [soloId] = uploadService.addMultipleFiles([new File(['a'], 'solo.mp3')]);
    expect(uploadService.getUpload(soloId)?.uploadBatchId).toBeUndefined();

    const [firstId, secondId] = uploadService.addMultipleFiles([
      new File(['a'], 'a.mp3'),
      new File(['b'], 'b.mp3'),
    ]);
    const first = uploadService.getUpload(firstId);
    const second = uploadService.getUpload(secondId);
    expect(first?.uploadBatchId).toBeDefined();
    expect(first?.uploadBatchId).toBe(second?.uploadBatchId);
  });
});

describe('concurrency cap', () => {
  it('never runs more than MAX_CONCURRENT_UPLOADS prepare calls at once', async () => {
    // Every /files/prepare call hangs, so nothing completes and the 4th queued
    // item has to wait for a slot rather than starting immediately.
    let resolveCount = 0;
    mockAxiosInstance.post.mockImplementation(() => {
      resolveCount += 1;
      return new Promise(() => {}); // never resolves
    });

    uploadService.addMultipleFiles([
      new File(['a'], 'a.mp3'),
      new File(['b'], 'b.mp3'),
      new File(['c'], 'c.mp3'),
      new File(['d'], 'd.mp3'),
    ]);

    // Let the microtask queue drain so processQueue's synchronous dispatch runs.
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    expect(resolveCount).toBe(3);
  });
});

describe('duplicate short-circuit', () => {
  it('completes immediately as a duplicate without ever sending a body', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared({ is_duplicate: true }));
    mockFingerprintFile.mockResolvedValue('deadbeef');

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    expect(uploadService.getUpload(id)?.isDuplicate).toBe(true);
    expect(mockAxiosDefault.put).not.toHaveBeenCalled();
    expect(mockToast.warning).toHaveBeenCalled();
  });

  it('treats the legacy POST 409 as a duplicate, not an upload failure', async () => {
    // The pre-check above is the usual way a duplicate is caught, but it is not the
    // only one: `POST /files` re-checks server-side and answers 409 with the uuid of
    // the file that already holds this content (files/upload.py). That is the backstop
    // for the two cases the pre-check cannot cover — the same content uploaded between
    // prepare and POST, and a fingerprint that was skipped for the pre-check but still
    // reached the form data. Reporting it as a failed upload tells the user something
    // went wrong when in fact the server did exactly the right thing.
    mockFingerprintFile.mockResolvedValue('deadbeef');
    mockAxiosInstance.post
      .mockResolvedValueOnce(prepared({ upload_url: null, upload_method: null }))
      .mockRejectedValueOnce({
        response: {
          status: 409,
          data: {
            detail: {
              message: 'A file with this content already exists.',
              duplicate_file_uuid: 'the-file-you-already-have',
            },
          },
        },
      });

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    expect(uploadService.getUpload(id)?.isDuplicate).toBe(true);
    expect(mockToast.warning).toHaveBeenCalled();
    expect(mockToast.error).not.toHaveBeenCalled();
  });

  it('still fails a 409 that carries no duplicate uuid', async () => {
    // The negative control. 409 means "conflict", not "duplicate" — reading every
    // conflict as a successful dedup would silently swallow a genuine failure and
    // report a file as safely stored when nothing was written.
    mockFingerprintFile.mockResolvedValue('deadbeef');
    mockAxiosInstance.post
      .mockResolvedValueOnce(prepared({ upload_url: null, upload_method: null }))
      .mockRejectedValueOnce({
        response: { status: 409, data: { detail: 'Upload session already finalized' } },
      });

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'));

    expect(uploadService.getUpload(id)?.isDuplicate).not.toBe(true);
  });
});

describe('presigned PUT flow', () => {
  it('uploads via presigned PUT then finalizes, sending the computed fingerprint', async () => {
    mockFingerprintFile.mockResolvedValue('abc123');
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    mockAxiosDefault.put.mockResolvedValueOnce({ headers: { etag: '"x"' } });

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    expect(mockAxiosDefault.put).toHaveBeenCalledWith(
      'https://minio/presigned',
      expect.anything(),
      expect.objectContaining({ cancelToken: 'cancel-token' })
    );
    const completeCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files/complete');
    expect(completeCall?.[1]).toMatchObject({ file_id: 'file-uuid-1', file_hash: 'abc123' });
  });

  it('skips fingerprinting for a recording (Blob, not File) — nothing to deduplicate', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());

    const id = uploadService.addUpload('recording', new Blob(['a']), 'recording.webm');
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    expect(mockFingerprintFile).not.toHaveBeenCalled();
    const completeCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files/complete');
    expect(completeCall?.[1]).toMatchObject({ file_hash: null });
  });

  it('marks dedupSkipped and warns, but still proceeds, when fingerprinting fails', async () => {
    mockFingerprintFile.mockRejectedValue(new Error('NotReadableError'));
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    expect(uploadService.getUpload(id)?.dedupSkipped).toBe(true);
    expect(mockToast.warning).toHaveBeenCalled();
  });

  it('falls back to the legacy POST path on a plain network error from the presigned PUT', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared()).mockResolvedValueOnce({ data: {} }); // the legacy POST /files
    mockAxiosDefault.put.mockRejectedValueOnce(new Error('ECONNRESET'));

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    const legacyCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacyCall).toBeDefined();
  });

  it('does NOT fall back to legacy on a stall — re-sending through the API container would stall too', async () => {
    mockCreateStallWatchdog.mockReturnValue({
      signal: undefined,
      stalled: true,
      notifyProgress: vi.fn(),
      dispose: vi.fn(),
    });
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    mockAxiosDefault.put.mockRejectedValueOnce(new Error('timed out'));

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'));

    const legacyCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacyCall).toBeUndefined();
  });

  it('drops the dead attempt’s phase text when an upload fails, leaving only the error', async () => {
    // The tray showed "Uploading..." (or "Calculating file hash...") under a failed row.
    mockCreateStallWatchdog.mockReturnValue({
      signal: undefined,
      stalled: true,
      notifyProgress: vi.fn(),
      dispose: vi.fn(),
    });
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    mockAxiosDefault.put.mockRejectedValueOnce(new Error('timed out'));

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'));

    const failed = uploadService.getUpload(id);
    expect(failed?.error).toBeTruthy();
    expect(failed?.statusText).toBeUndefined();
    expect(failed?.estimatedTime).toBeUndefined();
  });

  it('does NOT fall back to legacy on a user cancellation', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    const cancelled = Object.assign(new Error('canceled'), { __CANCEL__: true });
    mockAxiosDefault.put.mockRejectedValueOnce(cancelled);

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'));

    const legacyCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacyCall).toBeUndefined();
  });

  // Issue #911: a 503 from /files/complete is `main.py`'s OpenTranscribeError handler
  // surfacing a deterministic ASRConfigurationError (issue #905) — retrying via the
  // legacy full-body POST would fail identically, at the cost of a wasted multi-GB
  // re-upload. The body already landed in MinIO by this point, so the failure is
  // ONLY reachable once the PUT itself has resolved.
  it('does NOT fall back to legacy when /files/complete fails with a 503 (deterministic dispatch refusal)', async () => {
    const asrRefusal = Object.assign(new Error('Request failed with status code 503'), {
      response: {
        status: 503,
        data: { detail: 'No local ASR provider is configured on this deployment.' },
      },
    });
    mockAxiosInstance.post.mockResolvedValueOnce(prepared()).mockRejectedValueOnce(asrRefusal);
    mockAxiosDefault.put.mockResolvedValueOnce({ headers: { etag: '"x"' } });

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'));

    const legacyCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacyCall).toBeUndefined();
    expect(uploadService.getUpload(id)?.error).toContain(
      'No local ASR provider is configured on this deployment.'
    );
  });

  // Control: a genuinely transient failure from the SAME call (/files/complete, not
  // the PUT) must still fall back exactly as before this change.
  it('still falls back to legacy when /files/complete fails with a transient (non-503) error', async () => {
    const transientFailure = Object.assign(new Error('Request failed with status code 500'), {
      response: { status: 500, data: { detail: 'Internal Server Error' } },
    });
    mockAxiosInstance.post
      .mockResolvedValueOnce(prepared())
      .mockRejectedValueOnce(transientFailure)
      .mockResolvedValueOnce({ data: {} }); // the legacy POST /files
    mockAxiosDefault.put.mockResolvedValueOnce({ headers: { etag: '"x"' } });

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    const legacyCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacyCall).toBeDefined();
  });
});

describe('multipart delegation', () => {
  it('routes through uploadInParts and finalizes with the returned parts', async () => {
    const plan = {
      upload_id: 'u1',
      part_size: 5,
      part_count: 2,
      batch_size: 2,
      expires_in: 3600,
      urls: {},
    };
    mockAxiosInstance.post.mockResolvedValueOnce(
      prepared({ upload_method: 'MULTIPART', multipart: plan, upload_url: undefined })
    );
    mockUploadInParts.mockResolvedValueOnce({
      parts: [
        { part_number: 1, etag: 'e1' },
        { part_number: 2, etag: 'e2' },
      ],
    });

    const id = uploadService.addUpload('file', new File(['a'.repeat(10)], 'big.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    expect(mockUploadInParts).toHaveBeenCalledWith(
      expect.objectContaining({ fileId: 'file-uuid-1', resume: false })
    );
    const completeCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files/complete');
    expect(completeCall?.[1]).toMatchObject({
      parts: [
        { part_number: 1, etag: 'e1' },
        { part_number: 2, etag: 'e2' },
      ],
    });
    // The parked session must be cleared once assembly is confirmed.
    expect(uploadService.getUpload(id)?.multipart).toBeUndefined();
  });

  it('resumes the parked multipart session on retry instead of restarting from /prepare', async () => {
    const plan = {
      upload_id: 'u1',
      part_size: 5,
      part_count: 2,
      batch_size: 2,
      expires_in: 3600,
      urls: {},
    };
    mockAxiosInstance.post.mockResolvedValueOnce(
      prepared({ upload_method: 'MULTIPART', multipart: plan, upload_url: undefined })
    );
    mockUploadInParts.mockRejectedValueOnce(new Error('mid-transfer network drop'));

    vi.useFakeTimers();
    try {
      const id = uploadService.addUpload('file', new File(['a'.repeat(10)], 'big.mp3'));
      await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'), {
        timeout: 5000,
      });

      // The session must survive the failure so a retry can resume it.
      expect(uploadService.getUpload(id)?.multipart).toMatchObject({ fileId: 'file-uuid-1' });

      mockUploadInParts.mockResolvedValueOnce({ parts: [{ part_number: 1, etag: 'e1' }] });
      await vi.advanceTimersByTimeAsync(RETRY_DELAY_FOR_FIRST_ATTEMPT);
      await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'), {
        timeout: 5000,
      });

      // Second call must resume — not re-signed from scratch via /prepare.
      expect(mockUploadInParts).toHaveBeenCalledTimes(2);
      expect(mockUploadInParts.mock.calls[1][0]).toMatchObject({ resume: true });
      const prepareCalls = mockAxiosInstance.post.mock.calls.filter(
        (c) => c[0] === '/files/prepare'
      );
      expect(prepareCalls).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  });
});

// Upper bound for the first retry's delay from the shared `reconnectDelayMs(1)`
// backoff (H4a): equal jitter over [1000, 2000). Advancing by the max keeps this
// deterministic regardless of the jittered draw.
const RETRY_DELAY_FOR_FIRST_ATTEMPT = 2000;

describe('retry and give-up', () => {
  it('schedules a retry with an incremented retryCount after a transient failure', async () => {
    mockAxiosInstance.post.mockRejectedValueOnce(new Error('server hiccup'));

    vi.useFakeTimers();
    try {
      const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
      await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'), {
        timeout: 5000,
      });
      expect(uploadService.getUpload(id)?.retryCount).toBe(0);

      mockAxiosInstance.post.mockResolvedValueOnce(prepared());
      await vi.advanceTimersByTimeAsync(RETRY_DELAY_FOR_FIRST_ATTEMPT);

      await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'), {
        timeout: 5000,
      });
      expect(uploadService.getUpload(id)?.retryCount).toBe(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('gives up after the retry ceiling and releases an abandoned multipart session', async () => {
    const plan = {
      upload_id: 'u1',
      part_size: 5,
      part_count: 1,
      batch_size: 1,
      expires_in: 3600,
      urls: {},
    };
    mockAxiosInstance.post.mockResolvedValue(
      prepared({ upload_method: 'MULTIPART', multipart: plan, upload_url: undefined })
    );
    mockUploadInParts.mockRejectedValue(new Error('always fails'));

    vi.useFakeTimers();
    try {
      const id = uploadService.addUpload('file', new File(['a'.repeat(10)], 'big.mp3'));

      // MAX_RETRIES = 3: the initial attempt plus 3 retries all fail.
      for (let i = 0; i < 4; i++) {
        await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'), {
          timeout: 5000,
        });
        await vi.advanceTimersByTimeAsync(60000);
      }

      expect(uploadService.getUpload(id)?.multipart).toBeUndefined();
      expect(mockAxiosInstance.delete).toHaveBeenCalledWith('/files/file-uuid-1');
      expect(mockToast.error).toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });
});

function extractedAudioMetadata(overrides: Record<string, unknown> = {}) {
  return {
    originalFileName: 'source.mp4',
    originalFileSize: 999,
    originalFileType: 'video/mp4',
    originalLastModified: 0,
    originalFingerprint: 'video-fingerprint',
    extractedAudioSize: 10,
    extractedFileName: 'source.opus',
    extractedFileType: 'audio/opus',
    compressionRatio: 90,
    extractionDate: '2026-01-01T00:00:00.000Z',
    extractionDuration: 100,
    videoMetadata: {},
    ...overrides,
  };
}

describe('uploadExtractedAudio', () => {
  it('uploads via presigned PUT then finalizes, carrying the source-video fingerprint', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    mockAxiosDefault.put.mockResolvedValueOnce({ headers: { etag: '"x"' } });

    const id = uploadService.addExtractedAudio(
      new Blob(['a'.repeat(10)]),
      'extracted.opus',
      extractedAudioMetadata(),
      90
    );
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    const completeCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files/complete');
    expect(completeCall?.[1]).toMatchObject({ file_hash: 'video-fingerprint' });
  });

  // BC-2 regression: uploadExtractedAudio previously had NO multipart branch at
  // all, unlike uploadFile(). A backend response of upload_method: 'MULTIPART'
  // for a large extracted-audio blob silently fell through to the legacy
  // FormData POST /files path — exactly what multipart exists to avoid.
  it('routes through the multipart flow when the backend prepares one, same as uploadFile()', async () => {
    const plan = {
      upload_id: 'u1',
      part_size: 5,
      part_count: 2,
      batch_size: 2,
      expires_in: 3600,
      urls: {},
    };
    mockAxiosInstance.post.mockResolvedValueOnce(
      prepared({ upload_method: 'MULTIPART', multipart: plan, upload_url: undefined })
    );
    mockUploadInParts.mockResolvedValueOnce({
      parts: [
        { part_number: 1, etag: 'e1' },
        { part_number: 2, etag: 'e2' },
      ],
    });

    const id = uploadService.addExtractedAudio(
      new Blob(['a'.repeat(10)]),
      'big-extracted.opus',
      extractedAudioMetadata(),
      90
    );
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    expect(mockUploadInParts).toHaveBeenCalledWith(
      expect.objectContaining({ fileId: 'file-uuid-1', resume: false })
    );
    // The legacy FormData path must NEVER be used when the backend prepared multipart.
    const legacyCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacyCall).toBeUndefined();
    const completeCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files/complete');
    expect(completeCall?.[1]).toMatchObject({
      parts: [
        { part_number: 1, etag: 'e1' },
        { part_number: 2, etag: 'e2' },
      ],
    });
    expect(uploadService.getUpload(id)?.multipart).toBeUndefined();
  });

  it('does NOT fall back to legacy on a stall, same as uploadFile()', async () => {
    mockCreateStallWatchdog.mockReturnValue({
      signal: undefined,
      stalled: true,
      notifyProgress: vi.fn(),
      dispose: vi.fn(),
    });
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    mockAxiosDefault.put.mockRejectedValueOnce(new Error('timed out'));

    const id = uploadService.addExtractedAudio(
      new Blob(['a']),
      'extracted.opus',
      extractedAudioMetadata(),
      90
    );
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'));

    const legacyCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacyCall).toBeUndefined();
  });
});

// Issue #1008: a server can disable the API-mediated `POST /files` fallback and says so
// on /system/capabilities. The upload service must then never send a body to that
// route: a failed presigned attempt is surfaced as a (retried) failure instead.
describe('API-mediated fallback disabled by the server', () => {
  beforeEach(() => {
    capabilities.update((state) => ({ ...state, apiMediatedUploadEnabled: false }));
  });

  afterEach(() => {
    capabilities.update((state) => ({ ...state, apiMediatedUploadEnabled: true }));
  });

  it('does NOT fall back to legacy on a network error from the presigned PUT', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    mockAxiosDefault.put.mockRejectedValueOnce(new Error('ECONNRESET'));

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'));

    const legacyCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacyCall).toBeUndefined();
    expect(uploadService.getUpload(id)?.error).toContain('ECONNRESET');
  });

  it('does NOT fall back to legacy on a transient /files/complete failure', async () => {
    const transientFailure = Object.assign(new Error('Request failed with status code 500'), {
      response: { status: 500, data: { detail: 'Internal Server Error' } },
    });
    mockAxiosInstance.post
      .mockResolvedValueOnce(prepared())
      .mockRejectedValueOnce(transientFailure);
    mockAxiosDefault.put.mockResolvedValueOnce({ headers: { etag: '"x"' } });

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'));

    const legacyCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacyCall).toBeUndefined();
  });

  it('does NOT send the body to POST /files when no presigned plan was returned', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(
      prepared({ upload_url: undefined, upload_method: undefined, task_id: undefined })
    );

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'));

    const legacyCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacyCall).toBeUndefined();
  });

  it('retries on the presigned path and completes once the PUT succeeds', async () => {
    mockAxiosInstance.post
      .mockResolvedValueOnce(prepared()) // attempt 1: /files/prepare
      .mockResolvedValueOnce(prepared({ file_id: 'file-uuid-2' })) // attempt 2: /files/prepare
      .mockResolvedValueOnce({ data: {} }); // attempt 2: /files/complete
    mockAxiosDefault.put
      .mockRejectedValueOnce(new Error('ECONNRESET'))
      .mockResolvedValueOnce({ headers: { etag: '"x"' } });

    vi.useFakeTimers();
    try {
      const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
      await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'), {
        timeout: 5000,
      });
      await vi.advanceTimersByTimeAsync(RETRY_DELAY_FOR_FIRST_ATTEMPT);
      await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'), {
        timeout: 5000,
      });
    } finally {
      vi.useRealTimers();
    }

    expect(mockAxiosDefault.put).toHaveBeenCalledTimes(2);
    const legacyCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacyCall).toBeUndefined();
  });

  it('extracted audio does NOT fall back to legacy either', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    mockAxiosDefault.put.mockRejectedValueOnce(new Error('ECONNRESET'));

    const id = uploadService.addExtractedAudio(
      new Blob(['a']),
      'extracted.opus',
      extractedAudioMetadata(),
      90
    );
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'));

    const legacyCall = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacyCall).toBeUndefined();
  });
});

describe('cancelUpload', () => {
  it('cancels the in-flight request and releases an in-progress multipart session', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    // Never resolve the PUT so the upload stays "uploading" long enough to cancel.
    mockAxiosDefault.put.mockReturnValueOnce(new Promise(() => {}));

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('uploading'));

    uploadService.cancelUpload(id);

    expect(uploadService.getUpload(id)?.status).toBe('cancelled');
    expect(uploadService.getActiveUploads()).toHaveLength(0);
  });

  // BC-1 regression: retryUpload() had no status guard, so a pending automatic
  // retry timer could fire AFTER cancelUpload() and silently resurrect a
  // 'cancelled' item back to 'queued' — after its multipart session, if any,
  // was already released server-side via DELETE /files/{id}.
  it('a pending retry timer must not resurrect an upload that was cancelled in the meantime', async () => {
    mockAxiosInstance.post.mockRejectedValueOnce(new Error('server hiccup'));

    vi.useFakeTimers();
    try {
      const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
      await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'), {
        timeout: 5000,
      });

      // Cancel while the auto-retry setTimeout is still pending.
      uploadService.cancelUpload(id);
      expect(uploadService.getUpload(id)?.status).toBe('cancelled');

      // The retry timer now fires — it must be a no-op, not a resurrection.
      await vi.advanceTimersByTimeAsync(RETRY_DELAY_FOR_FIRST_ATTEMPT);
      expect(uploadService.getUpload(id)?.status).toBe('cancelled');
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('removeUpload', () => {
  // BC-3 regression: removeUpload()'s "still active" check only covered
  // 'uploading'/'processing', unlike every other "is this active" check in
  // the file (e.g. getActiveUploads()), which also treats 'preparing' as
  // active. Removing a 'preparing' item (e.g. still hashing) deleted the map
  // entry without cancelling its cancelToken, leaving the in-flight request
  // running uncancelled.
  it('cancels the cancelToken when removing an upload that is still preparing', async () => {
    // Never resolves, so the item stays in 'preparing' (set just before this
    // await) instead of advancing to 'uploading'. `Once` so it doesn't leak
    // into later tests' fingerprinting calls.
    mockFingerprintFile.mockReturnValueOnce(new Promise(() => {}));

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('preparing'));

    uploadService.removeUpload(id);

    const cancelSource = mockAxiosDefault.CancelToken.source.mock.results[0]?.value;
    expect(cancelSource?.cancel).toHaveBeenCalled();
    expect(uploadService.getUpload(id)).toBeUndefined();
  });
});

describe('reset()', () => {
  it('aborts every in-flight multipart session before clearing state', async () => {
    const plan = {
      upload_id: 'u1',
      part_size: 5,
      part_count: 1,
      batch_size: 1,
      expires_in: 3600,
      urls: {},
    };
    mockAxiosInstance.post.mockResolvedValueOnce(
      prepared({ upload_method: 'MULTIPART', multipart: plan, upload_url: undefined })
    );
    mockUploadInParts.mockReturnValueOnce(new Promise(() => {})); // never resolves

    const id = uploadService.addUpload('file', new File(['a'.repeat(10)], 'big.mp3'));
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.multipart).toBeDefined());

    uploadService.reset();

    expect(mockAxiosInstance.delete).toHaveBeenCalledWith('/files/file-uuid-1');
    expect(uploadService.getAllUploads()).toHaveLength(0);
    expect(localStorage.getItem('upload_queue')).toBeNull();
  });
});

// The upload wizard's per-file choices (transcription model, AI-summary toggle) used to be
// held in the component and dropped: the model reached no request at all (#1121), and the
// toggle was honoured only for URL imports -- while the review step told the user
// "Summary: No". Every ingest path has to carry both to the server.
describe('per-file transcription choices from the upload wizard', () => {
  const lastCall = (path: string) =>
    mockAxiosInstance.post.mock.calls.filter((c) => c[0] === path).at(-1)?.[1];

  it('sends the chosen model on /files/prepare and the summary opt-out on /files/complete', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    mockAxiosDefault.put.mockResolvedValueOnce({ headers: { etag: '"x"' } });

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'), undefined, {
      whisperModel: 'base',
      skipSummary: true,
    });
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    expect(lastCall('/files/prepare')).toMatchObject({ whisper_model: 'base' });
    expect(lastCall('/files/complete')).toMatchObject({ skip_summary: true });
  });

  it('sends neither when the user kept the defaults (a locked deployment sends nothing)', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    mockAxiosDefault.put.mockResolvedValueOnce({ headers: { etag: '"x"' } });

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'), undefined, {
      whisperModel: null,
      skipSummary: false,
    });
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    expect(lastCall('/files/prepare').whisper_model).toBeUndefined();
    expect(lastCall('/files/complete').skip_summary).toBeUndefined();
  });

  it('carries the choices onto every file of a bulk add', async () => {
    mockAxiosInstance.post.mockResolvedValue(prepared());
    mockAxiosDefault.put.mockResolvedValue({ headers: { etag: '"x"' } });

    const ids = uploadService.addMultipleFiles(
      [new File(['a'], 'a.mp3'), new File(['b'], 'b.mp3')],
      undefined,
      undefined,
      { whisperModel: 'base', skipSummary: true }
    );
    await vi.waitFor(() =>
      expect(ids.every((id) => uploadService.getUpload(id)?.status === 'completed')).toBe(true)
    );

    const prepares = mockAxiosInstance.post.mock.calls.filter((c) => c[0] === '/files/prepare');
    expect(prepares).toHaveLength(2);
    for (const call of prepares) expect(call[1]).toMatchObject({ whisper_model: 'base' });
    const completes = mockAxiosInstance.post.mock.calls.filter((c) => c[0] === '/files/complete');
    for (const call of completes) {
      expect(call[1]).toMatchObject({ skip_summary: true });
    }
  });

  it('carries the choices onto an audio track extracted from a video', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    mockAxiosDefault.put.mockResolvedValueOnce({ headers: { etag: '"x"' } });

    const id = uploadService.addExtractedAudio(
      new Blob(['a'.repeat(10)]),
      'extracted.opus',
      extractedAudioMetadata(),
      90,
      { whisperModel: 'base', skipSummary: true }
    );
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    expect(lastCall('/files/prepare')).toMatchObject({ whisper_model: 'base' });
    expect(lastCall('/files/complete')).toMatchObject({ skip_summary: true });
  });

  it('keeps the choices on the extracted-audio legacy fallback, as headers (#1201)', async () => {
    // Prepare succeeds, the presigned PUT fails, so the body goes through POST /files. The
    // main-file fallback always sent these headers; the extracted-audio one dropped them.
    mockAxiosInstance.post.mockResolvedValueOnce(prepared()).mockResolvedValueOnce({ data: {} });
    mockAxiosDefault.put.mockRejectedValueOnce(new Error('ECONNRESET'));

    const id = uploadService.addExtractedAudio(
      new Blob(['a'.repeat(10)]),
      'extracted.opus',
      extractedAudioMetadata(),
      90,
      { whisperModel: 'base', skipSummary: true }
    );
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    const legacy = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacy?.[2]?.headers).toMatchObject({
      'X-File-ID': 'file-uuid-1',
      'X-Skip-Summary': 'true',
    });
    expect(Object.keys(legacy?.[2]?.headers ?? {}).filter((k) => /speakers/i.test(k))).toEqual([]);
  });

  it('sends the model for a recording on /files/complete and /files/prepare and no speaker-count key (#1201)', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    mockAxiosDefault.put.mockResolvedValueOnce({ headers: { etag: '"x"' } });

    const id = uploadService.addUpload('recording', new Blob(['a']), 'rec.webm', {
      whisperModel: 'base',
    });
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    expect(lastCall('/files/prepare')).toMatchObject({ whisper_model: 'base' });
    for (const path of ['/files/prepare', '/files/complete']) {
      expect(Object.keys(lastCall(path)).filter((k) => /speakers/i.test(k))).toEqual([]);
    }
  });

  it('sends the model and no speaker-count key when importing a URL (#1201)', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce({ data: { uuid: 'url-file' } });

    const id = uploadService.addUpload('url', 'https://example.com/v', undefined, {
      whisperModel: 'base',
      skipSummary: true,
    });
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    expect(lastCall('/files/process-url')).toMatchObject({
      url: 'https://example.com/v',
      whisper_model: 'base',
      skip_summary: true,
    });
    expect(Object.keys(lastCall('/files/process-url')).filter((k) => /speakers/i.test(k))).toEqual(
      []
    );
  });

  it('keeps the summary opt-out on the legacy multipart fallback, as a header', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared()).mockResolvedValueOnce({ data: {} });
    mockAxiosDefault.put.mockRejectedValueOnce(new Error('ECONNRESET'));

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'), undefined, {
      whisperModel: 'base',
      skipSummary: true,
    });
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    const legacy = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files');
    expect(legacy?.[2]?.headers).toMatchObject({ 'X-Skip-Summary': 'true' });
    // The model rides on the row /files/prepare already recorded; the legacy route reads it
    // from there, so it must have been in the prepare body.
    expect(lastCall('/files/prepare')).toMatchObject({ whisper_model: 'base' });
  });
});

describe('consent notice', () => {
  const NOTICE = { key: 'us-biometric-release' as const, version: '2', sha256: 'c'.repeat(64) };

  it('sends the notice the uploader saw with a granted statement', async () => {
    mockAxiosInstance.post.mockResolvedValueOnce(prepared());
    mockAxiosDefault.put.mockResolvedValueOnce({ headers: { etag: '"x"' } });

    const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'), undefined, {
      voiceprintConsent: 'granted',
      voiceprintConsentNotice: NOTICE,
    });
    await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('completed'));

    const prepare = mockAxiosInstance.post.mock.calls.find((c) => c[0] === '/files/prepare');
    expect(prepare?.[1]).toMatchObject({
      voiceprint_consent: 'granted',
      voiceprint_consent_notice: NOTICE,
    });
  });

  it('stops, with its own sentence, when the server says the notice is no longer the one in force', async () => {
    mockAxiosInstance.post.mockRejectedValueOnce({
      response: { status: 409, data: { detail: { code: 'consent_notice_outdated' } } },
    });

    vi.useFakeTimers();
    try {
      const id = uploadService.addUpload('file', new File(['a'], 'a.mp3'), undefined, {
        voiceprintConsent: 'granted',
        voiceprintConsentNotice: NOTICE,
      });
      await vi.waitFor(() => expect(uploadService.getUpload(id)?.status).toBe('failed'), {
        timeout: 5000,
      });
      expect(uploadService.getUpload(id)?.error).toBe('upload.consentNoticeChanged');

      // A retry of the same request would be refused the same way: none is scheduled.
      await vi.advanceTimersByTimeAsync(120_000);
      expect(
        mockAxiosInstance.post.mock.calls.filter((c) => c[0] === '/files/prepare')
      ).toHaveLength(1);
      expect(uploadService.getUpload(id)?.retryCount).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
});
