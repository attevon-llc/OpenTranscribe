import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import LiveRecordingRecovery from '$components/live/LiveRecordingRecovery.svelte';
import { idleLiveSession, liveSession } from '$stores/live/liveSession';
import type { LiveRecordingState } from '$lib/api/live';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

const recoverSession = vi.fn();
vi.mock('$lib/api/live', async (orig) => ({
  ...(await orig<typeof import('$lib/api/live')>()),
  LiveApi: { recoverSession: (...a: unknown[]) => recoverSession(...a) },
}));

const SESSION = '0190c9a2-0000-7000-8000-0000000000aa';
const holes: LiveRecordingState = {
  session_uuid: SESSION,
  incomplete: true,
  missing_s: 12.4,
  assembly_failed: false,
  assembling: false,
  recoverable: true,
};
const failed: LiveRecordingState = { ...holes, missing_s: null, assembly_failed: true };
const backup = new Blob(['audio'], { type: 'audio/webm' });

function httpError(status: number, data: unknown = {}) {
  return Object.assign(new Error('x'), {
    isAxiosError: true,
    response: { status, data, headers: {} },
  });
}

function keepBackupFor(sessionUuid: string) {
  liveSession.set({
    ...idleLiveSession(),
    session: { session_uuid: sessionUuid } as never,
    backup,
  });
}

async function confirmReplace() {
  await fireEvent.click(await screen.findByRole('button', { name: 'Replace recording' }));
}

beforeEach(() => {
  vi.clearAllMocks();
  liveSession.set(idleLiveSession());
});
afterEach(() => liveSession.set(idleLiveSession()));

describe('LiveRecordingRecovery', () => {
  it('shows nothing for a recording that is whole, absent or cannot be replaced', () => {
    for (const recording of [
      null,
      undefined,
      { ...holes, incomplete: false },
      { ...holes, recoverable: false },
    ]) {
      const { unmount } = render(LiveRecordingRecovery, { props: { recording } });
      expect(screen.queryByTestId('live-recording-recovery')).toBeNull();
      unmount();
    }
  });

  it('says how much audio is missing, in whole seconds', () => {
    render(LiveRecordingRecovery, { props: { recording: holes } });
    const notice = screen.getByTestId('live-recording-recovery');
    expect(notice).toHaveTextContent('This live recording is incomplete');
    expect(notice).toHaveTextContent('About 12 s of audio could not be saved on the server');
  });

  it('says so when the server could not make the recording at all', () => {
    render(LiveRecordingRecovery, { props: { recording: failed } });
    const notice = screen.getByTestId('live-recording-recovery');
    expect(notice).toHaveTextContent('The server could not save this live recording');
    expect(notice).not.toHaveTextContent('could not be saved on the server. Those moments');
  });

  it('offers only the file picker when this tab holds no backup of the session', () => {
    keepBackupFor('another-session');
    render(LiveRecordingRecovery, { props: { recording: holes } });
    expect(screen.queryByTestId('live-recording-use-browser')).toBeNull();
    expect(screen.getByTestId('live-recording-choose')).toBeInTheDocument();
  });

  it("replaces the recording with the tab's own backup after a confirmation", async () => {
    keepBackupFor(SESSION);
    recoverSession.mockResolvedValue({ file_uuid: 'f-1' });
    const recovered = vi.fn();
    render(LiveRecordingRecovery, { props: { recording: holes }, events: { recovered } });

    await fireEvent.click(screen.getByTestId('live-recording-use-browser'));
    expect(recoverSession).not.toHaveBeenCalled();
    expect(await screen.findByText('Replace the recording?')).toBeInTheDocument();
    await confirmReplace();

    await waitFor(() => expect(recovered).toHaveBeenCalledTimes(1));
    expect(recoverSession).toHaveBeenCalledWith(SESSION, backup);
  });

  it('sends nothing when the confirmation is cancelled', async () => {
    keepBackupFor(SESSION);
    render(LiveRecordingRecovery, { props: { recording: holes } });
    await fireEvent.click(screen.getByTestId('live-recording-use-browser'));
    await fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
    expect(recoverSession).not.toHaveBeenCalled();
  });

  it('replaces the recording with a file the user saved earlier', async () => {
    recoverSession.mockResolvedValue({ file_uuid: 'f-1' });
    render(LiveRecordingRecovery, { props: { recording: holes } });
    const saved = new File(['audio'], 'live-backup.webm', { type: 'audio/webm' });

    await fireEvent.change(screen.getByTestId('live-recording-file'), {
      target: { files: [saved] },
    });
    await confirmReplace();

    await waitFor(() => expect(recoverSession).toHaveBeenCalledWith(SESSION, saved));
  });

  it.each([
    [409, /cannot be replaced right now/i],
    [400, /not audio the server accepts/i],
    [500, /upload failed/i],
  ])('explains a %i from the server and keeps the offer', async (status, message) => {
    keepBackupFor(SESSION);
    recoverSession.mockRejectedValue(httpError(status));
    const recovered = vi.fn();
    render(LiveRecordingRecovery, { props: { recording: holes }, events: { recovered } });

    await fireEvent.click(screen.getByTestId('live-recording-use-browser'));
    await confirmReplace();

    expect(await screen.findByTestId('live-recording-error')).toHaveTextContent(message);
    expect(recovered).not.toHaveBeenCalled();
    expect(screen.getByTestId('live-recording-use-browser')).toBeEnabled();
  });
});
