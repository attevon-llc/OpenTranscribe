import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  RECOVER_AUTO_AFTER_MS,
  armAutoRecover,
  errorKeyFor,
  recoverBackup,
} from '$lib/live/recoverBackup';

const recoverSession = vi.fn();
const addRecording = vi.fn();
vi.mock('$lib/api/live', async (orig) => ({
  ...(await orig<typeof import('$lib/api/live')>()),
  LiveApi: { recoverSession: (...a: unknown[]) => recoverSession(...a) },
}));
vi.mock('$stores/upload/uploads', () => ({
  uploadsStore: { addRecording: (...a: unknown[]) => addRecording(...a) },
}));

const backup = new Blob(['audio'], { type: 'audio/webm' });

function httpError(status: number) {
  return Object.assign(new Error('x'), {
    isAxiosError: true,
    response: { status, data: {}, headers: {} },
  });
}

beforeEach(() => vi.clearAllMocks());

describe('recoverBackup', () => {
  it('posts the backup to the session and returns the file', async () => {
    recoverSession.mockResolvedValue({ file_uuid: 'f-9' });
    expect(await recoverBackup('s-1', backup)).toEqual({ kind: 'recovered', fileUuid: 'f-9' });
    expect(recoverSession).toHaveBeenCalledWith('s-1', backup);
    expect(addRecording).not.toHaveBeenCalled();
  });

  it('falls back to the normal upload when the session is gone (404)', async () => {
    recoverSession.mockRejectedValue(httpError(404));
    expect(await recoverBackup('s-1', backup)).toEqual({ kind: 'fallback' });
    expect(addRecording).toHaveBeenCalledWith(backup, expect.stringMatching(/\.webm$/));
  });

  it.each([
    [409, 'live.recover.err.conflict'],
    [400, 'live.recover.err.notAudio'],
    [403, 'live.recover.err.serviceToken'],
    [500, 'live.recover.uploadFailed'],
  ])('reports status %i as %s and does not upload', async (status, key) => {
    recoverSession.mockRejectedValue(httpError(status));
    expect(await recoverBackup('s-1', backup)).toEqual({ kind: 'error', messageKey: key });
    expect(addRecording).not.toHaveBeenCalled();
  });

  it('reports a network failure with the generic message', async () => {
    recoverSession.mockRejectedValue(new Error('offline'));
    expect(errorKeyFor(null)).toBe('live.recover.uploadFailed');
    expect(await recoverBackup('s-1', backup)).toEqual({
      kind: 'error',
      messageKey: 'live.recover.uploadFailed',
    });
  });
});

describe('armAutoRecover', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('fires inside the server abandon window (120 s default), not after it', () => {
    expect(RECOVER_AUTO_AFTER_MS).toBeLessThan(120_000);
    const run = vi.fn();
    armAutoRecover(run);
    vi.advanceTimersByTime(RECOVER_AUTO_AFTER_MS - 1);
    expect(run).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(run).toHaveBeenCalledTimes(1);
  });

  it('does not fire once cancelled', () => {
    const run = vi.fn();
    armAutoRecover(run)();
    vi.advanceTimersByTime(RECOVER_AUTO_AFTER_MS * 2);
    expect(run).not.toHaveBeenCalled();
  });
});
