import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import { get } from 'svelte/store';
import type { LiveSessionCreated } from '$lib/api/live';
import { dispatchLive, idleLiveSession, liveSession } from '$stores/liveSession';
import { websocketStore } from '$stores/websocket';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ plurals: true })
);
vi.mock('$app/navigation', () => ({ goto: vi.fn(), beforeNavigate: vi.fn() }));
vi.mock('$lib/i18n', () => ({
  translateSpeakerLabel: (name: string) => name.replace('SPEAKER_', 'Speaker '),
}));
vi.mock('$app/paths', () => ({ resolve: (p: string) => p }));
const startLive = vi.fn();
const confirmSpeaker = vi.fn();
const nameSpeaker = vi.fn(async () => undefined);
const listSpeakers = vi.fn(async () => [] as { uuid: string; name: string }[]);
const recoverSession = vi.fn();
const addRecording = vi.fn();
vi.mock('$stores/uploads', () => ({
  uploadsStore: { addRecording: (...a: unknown[]) => addRecording(...a) },
}));
const toastSuccess = vi.fn();
const toastError = vi.fn();
const stopLive = vi.fn(async () => undefined);
const resetLive = vi.fn(async () => {
  dispatchLive({ type: 'reset' });
});
vi.mock('$lib/live/sessionController', () => ({
  startLive: (...a: unknown[]) => startLive(...a),
  stopLive: () => stopLive(),
  resetLive: () => resetLive(),
  confirmSpeaker: (...a: unknown[]) => confirmSpeaker(...a),
  dismissSpeakerSuggestion: vi.fn(),
}));
vi.mock('$lib/api/live', async (orig) => ({
  ...(await orig<typeof import('$lib/api/live')>()),
  LiveApi: {
    listEngines: vi.fn(async () => []),
    recoverSession: (...a: unknown[]) => recoverSession(...a),
  },
}));
const announce = vi.fn();
vi.mock('$lib/transcriptCore/announcer', () => ({
  createAnnouncer: () => ({
    announce: (...a: unknown[]) => announce(...a),
    alert: vi.fn(),
    destroy: vi.fn(),
  }),
}));
vi.mock('$lib/api/speakerClusters', () => ({
  listProfiles: vi.fn(async () => [{ uuid: 'p-1', name: 'Ada Lovelace' }]),
}));
vi.mock('$lib/api/liveSpeakers', () => ({
  liveIdentityWriter: {
    listSpeakers: (...a: unknown[]) => listSpeakers(...(a as [])),
    nameSpeaker: (...a: unknown[]) => nameSpeaker(...(a as [])),
  },
}));
vi.mock('$stores/toast', () => ({
  toastStore: {
    success: (...a: unknown[]) => toastSuccess(...a),
    error: (...a: unknown[]) => toastError(...a),
  },
}));
vi.mock('$stores/privacyPolicy', () => ({ loadEffectivePrivacy: vi.fn(async () => null) }));

import LiveSessionView from '$components/live/LiveSessionView.svelte';

const session: LiveSessionCreated = {
  session_uuid: 's-1',
  file_uuid: 'f-1',
  ws_url: '/engine/e/v1/live',
  subprotocol: 'ot-live.v1',
  token: 't',
  token_expires_at: '2026-12-06T12:00:00Z',
  engine_id: 'e',
  engines_available: ['parakeet'],
  identity_display: 'name_unconfirmed',
  captions: 'live',
  max_duration_s: 7200,
};

const ready = {
  type: 'ready' as const,
  seq: 1,
  t: 0,
  session_uuid: 's-1',
  engine: 'parakeet' as const,
  engine_reason: 'requested',
  model: 'm',
  tick_ms: 160,
  commit_policy: 'local_agreement2' as const,
  latency_class: 'medium' as const,
  voiceprints: 'ready' as const,
  identity_display: 'name_unconfirmed' as const,
  captions: 'live' as const,
  limits: { max_s: 7200, max_frame_ms: 200, send_buffer_ms: 2000 },
};

function toLive() {
  dispatchLive({ type: 'start_requested' });
  dispatchLive({ type: 'session_created', session });
  dispatchLive({ type: 'frame', frame: ready });
}

beforeEach(() => {
  liveSession.set(idleLiveSession());
  Element.prototype.scrollTo = vi.fn();
  startLive.mockClear();
  confirmSpeaker.mockClear();
  nameSpeaker.mockClear();
  listSpeakers.mockReset();
  listSpeakers.mockResolvedValue([]);
  toastSuccess.mockClear();
  toastError.mockClear();
  announce.mockClear();
});

describe('LiveSessionView', () => {
  it('shows the setup card when idle', () => {
    render(LiveSessionView);
    expect(screen.getByTestId('live-setup-card')).toBeInTheDocument();
    expect(screen.getByTestId('live-recording-notice')).toHaveTextContent(
      /know they are being recorded/i
    );
  });

  it('shows the status bar, the transcript and the speaker rail while live', () => {
    render(LiveSessionView);
    toLive();
    return vi.waitFor(() => {
      expect(screen.getByTestId('live-status-bar')).toBeInTheDocument();
      expect(screen.getByTestId('live-transcript')).toBeInTheDocument();
      expect(screen.getByTestId('live-speaker-rail')).toBeInTheDocument();
      expect(screen.getByTestId('live-connection-pill')).toHaveTextContent(/parakeet/i);
    });
  });

  it('warns that it is still recording when the connection is slow', async () => {
    render(LiveSessionView);
    toLive();
    dispatchLive({ type: 'recording_only' });
    expect(await screen.findByTestId('live-recording-only')).toHaveTextContent(/still recording/i);
  });

  it('replaces the transcript with an explanation when captions are after the session', async () => {
    render(LiveSessionView);
    toLive();
    liveSession.update((s) => ({ ...s, ready: { ...ready, captions: 'after_session' } }));
    expect(await screen.findByTestId('live-after-session')).toBeInTheDocument();
    expect(screen.queryByTestId('live-transcript')).toBeNull();
  });

  it('tells the user when live text lost sync and that recording goes on', async () => {
    render(LiveSessionView);
    toLive();
    dispatchLive({ type: 'out_of_sync' });
    expect(await screen.findByTestId('live-out-of-sync')).toHaveTextContent(/still recording/i);
    expect(screen.getByTestId('live-stop')).toBeInTheDocument();
  });

  it('Stop asks the controller to stop', async () => {
    render(LiveSessionView);
    toLive();
    await fireEvent.click(await screen.findByTestId('live-stop'));
    expect(stopLive).toHaveBeenCalledTimes(1);
  });

  it('shows the busy notice with a countdown and the record-only action', async () => {
    render(LiveSessionView);
    dispatchLive({ type: 'start_requested' });
    dispatchLive({ type: 'failed', failure: { kind: 'no_slot', retryAfterS: 30 } });
    expect(await screen.findByTestId('live-notice')).toHaveTextContent(/slots are busy/i);
    expect(screen.getByRole('button', { name: /try again in 30 s/i })).toBeDisabled();
    expect(screen.getByRole('button', { name: /record now/i })).toBeInTheDocument();
  });

  it('shows the end card with Open the file once the session ended, without navigating', async () => {
    render(LiveSessionView);
    toLive();
    dispatchLive({ type: 'stop_requested' });
    dispatchLive({
      type: 'frame',
      frame: {
        type: 'ended',
        seq: 9,
        t: 5,
        reason: 'client_stop',
        duration_s: 5,
        file_uuid: 'f-1',
        final_words: 3,
      },
    });
    expect(await screen.findByTestId('live-end-card')).toBeInTheDocument();
    expect(screen.getByTestId('live-end-refining')).toBeInTheDocument();
    expect(screen.getByTestId('live-open-file')).toBeInTheDocument();
    expect(get(liveSession).phase).toBe('refining');
  });

  it('confirms the profile the user picks under "Name this speaker", and pins nothing else', async () => {
    render(LiveSessionView);
    toLive();
    dispatchLive({
      type: 'frame',
      frame: { type: 'speaker', seq: 2, t: 2, speaker: 1, first_heard: 0 } as never,
    });
    // The test environment reports a narrow screen: the speaker is a chip until it is opened.
    await fireEvent.click(await screen.findByTestId('live-speaker-chip-1'));
    await fireEvent.click(await screen.findByTestId('live-name-speaker-open'));
    await fireEvent.input(screen.getByRole('combobox'), { target: { value: 'ada' } });
    await fireEvent.click(await screen.findByRole('option', { name: 'Ada Lovelace' }));
    expect(confirmSpeaker).toHaveBeenCalledTimes(1);
    expect(confirmSpeaker).toHaveBeenCalledWith(1, 'p-1');
  });

  it('offers the browser backup after a lost connection', async () => {
    render(LiveSessionView);
    toLive();
    dispatchLive({ type: 'backup_ready', backup: new Blob(['x']) });
    dispatchLive({ type: 'socket_closed', code: 1006, expected: false });
    expect(await screen.findByRole('alertdialog')).toHaveTextContent(/safe in this browser/i);
    expect(screen.getByTestId('live-recover-upload')).toBeEnabled();
  });

  const lose = () => {
    toLive();
    dispatchLive({ type: 'backup_ready', backup: new Blob(['x']) });
    dispatchLive({ type: 'socket_closed', code: 1006, expected: false });
  };
  const httpError = (status: number) =>
    Object.assign(new Error('x'), {
      isAxiosError: true,
      response: { status, data: {}, headers: {} },
    });

  it('posts the backup on click and links the recovered file', async () => {
    recoverSession.mockResolvedValue({ file_uuid: 'f-7' });
    render(LiveSessionView);
    lose();
    await fireEvent.click(await screen.findByTestId('live-recover-upload'));
    expect(recoverSession).toHaveBeenCalledTimes(1);
    expect(await screen.findByTestId('live-recover-file-link')).toHaveAttribute(
      'href',
      expect.stringContaining('/files/')
    );
    expect(screen.getByTestId('live-recover-status')).toHaveAttribute('aria-live', 'polite');
  });

  it('says precisely why a 409 was refused, and keeps the download', async () => {
    recoverSession.mockRejectedValue(httpError(409));
    render(LiveSessionView);
    lose();
    await fireEvent.click(await screen.findByTestId('live-recover-upload'));
    expect(await screen.findByTestId('live-recover-error')).toHaveTextContent(
      /still starting or was ended/i
    );
    expect(screen.getByTestId('live-recover-upload')).toBeEnabled();
  });

  it('uploads the backup as a new recording when the session is gone', async () => {
    recoverSession.mockRejectedValue(httpError(404));
    render(LiveSessionView);
    lose();
    await fireEvent.click(await screen.findByTestId('live-recover-upload'));
    expect(await screen.findByText(/no longer exists on the server/i)).toBeInTheDocument();
    expect(addRecording).toHaveBeenCalledTimes(1);
  });

  it('posts on its own before the server abandon window (120 s) closes', async () => {
    vi.useFakeTimers();
    try {
      recoverSession.mockResolvedValue({ file_uuid: 'f-8' });
      render(LiveSessionView);
      lose();
      await vi.advanceTimersByTimeAsync(119_000);
      expect(recoverSession).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('refinement from file-status notifications', () => {
  const endSession = () => {
    toLive();
    dispatchLive({ type: 'stop_requested' });
    dispatchLive({
      type: 'frame',
      frame: {
        type: 'ended',
        seq: 9,
        t: 5,
        reason: 'client_stop',
        duration_s: 5,
        file_uuid: 'f-1',
        final_words: 3,
      } as never,
    });
  };
  const status = (fileId: string, state: string) =>
    websocketStore.addNotification({
      type: 'transcription_status',
      title: 't',
      message: 'm',
      status: state as 'processing' | 'completed',
      data: { file_id: fileId, status: state },
    });

  beforeEach(() => websocketStore.clearAll());

  it('moves to ended when the file reports its transcription completed', async () => {
    render(LiveSessionView);
    endSession();
    await screen.findByTestId('live-end-refining');
    status('f-1', 'completed');
    await vi.waitFor(() => expect(get(liveSession).phase).toBe('ended'));
  });

  it('keeps refining for another file and for a file still processing', async () => {
    render(LiveSessionView);
    endSession();
    await screen.findByTestId('live-end-refining');
    status('f-2', 'completed');
    status('f-1', 'processing');
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(get(liveSession).phase).toBe('refining');
  });
});

describe('caption stage', () => {
  it('opens from the status bar and closes from Exit captions', async () => {
    render(LiveSessionView);
    toLive();
    await fireEvent.click(await screen.findByTestId('live-captions-open'));
    expect(await screen.findByTestId('live-caption-stage')).toBeInTheDocument();
    await fireEvent.click(screen.getByTestId('live-captions-exit'));
    expect(screen.queryByTestId('live-caption-stage')).toBeNull();
  });

  it('is not offered when the transcript comes after the session', async () => {
    render(LiveSessionView);
    toLive();
    liveSession.update((s) => ({ ...s, ready: { ...ready, captions: 'after_session' } }));
    await screen.findByTestId('live-after-session');
    expect(screen.queryByTestId('live-captions-open')).toBeNull();
  });
});

describe('LiveSessionView hand-off of confirmed identities', () => {
  const confirmAndEnd = () => {
    toLive();
    dispatchLive({
      type: 'frame',
      frame: { type: 'speaker', seq: 2, t: 2, speaker: 2, first_heard: 0 } as never,
    });
    dispatchLive({ type: 'identity_confirmed', speaker: 2, profileUuid: 'p-1' });
    dispatchLive({ type: 'stop_requested' });
    dispatchLive({
      type: 'frame',
      frame: {
        type: 'ended',
        seq: 9,
        t: 5,
        reason: 'client_stop',
        duration_s: 5,
        file_uuid: 'f-1',
        final_words: 3,
      } as never,
    });
  };

  it('writes the confirmed name to the saved draft, tells the user, and forgets the choice', async () => {
    listSpeakers.mockResolvedValue([{ uuid: 'u-2', name: 'SPEAKER_02' }]);
    render(LiveSessionView);
    confirmAndEnd();
    await vi.waitFor(() => expect(nameSpeaker).toHaveBeenCalledWith('u-2', 'Ada Lovelace'));
    expect(listSpeakers).toHaveBeenCalledWith('f-1');
    await vi.waitFor(() => expect(get(liveSession).pendingIdentities).toEqual([]));
    expect(toastSuccess).toHaveBeenCalledTimes(1);
    expect(toastError).not.toHaveBeenCalled();
  });

  it('waits for the draft to exist and tries again when the file changes', async () => {
    render(LiveSessionView);
    confirmAndEnd();
    await vi.waitFor(() => expect(listSpeakers).toHaveBeenCalledTimes(1));
    expect(nameSpeaker).not.toHaveBeenCalled();
    expect(get(liveSession).pendingIdentities).toHaveLength(1);

    listSpeakers.mockResolvedValue([{ uuid: 'u-2', name: 'SPEAKER_02' }]);
    websocketStore.addNotification({
      type: 'transcript_ready',
      title: 't',
      message: 'm',
      data: { file_id: 'f-1' },
    });
    await vi.waitFor(() => expect(nameSpeaker).toHaveBeenCalledWith('u-2', 'Ada Lovelace'));
  });

  it('says once that a name could not be saved, and keeps the choice', async () => {
    listSpeakers.mockResolvedValue([{ uuid: 'u-2', name: 'SPEAKER_02' }]);
    nameSpeaker.mockRejectedValue(new Error('403'));
    render(LiveSessionView);
    confirmAndEnd();
    await vi.waitFor(() => expect(toastError).toHaveBeenCalledTimes(1));
    expect(get(liveSession).pendingIdentities).toHaveLength(1);
    expect(toastSuccess).not.toHaveBeenCalled();
  });

  it('writes nothing when no one was named', async () => {
    render(LiveSessionView);
    toLive();
    dispatchLive({ type: 'stop_requested' });
    dispatchLive({
      type: 'frame',
      frame: {
        type: 'ended',
        seq: 9,
        t: 5,
        reason: 'client_stop',
        duration_s: 5,
        file_uuid: 'f-1',
        final_words: 3,
      } as never,
    });
    await screen.findByTestId('live-end-refining');
    expect(listSpeakers).not.toHaveBeenCalled();
    expect(nameSpeaker).not.toHaveBeenCalled();
  });
});

describe('LiveSessionView announcements (one quiet voice)', () => {
  const frames = (...list: Record<string, unknown>[]) =>
    list.forEach((frame, i) =>
      dispatchLive({ type: 'frame', frame: { seq: 2 + i, t: 1 + i, ...frame } as never })
    );
  const settledLine = [
    { type: 'turn', start: 0, end: 5, speaker: 1, provisional: false },
    {
      type: 'final',
      utt: 1,
      idx: 0,
      words: [
        { w: 'Hello', start: 0, end: 0.4, conf: 1 },
        { w: 'there', start: 0.4, end: 0.8, conf: 1 },
      ],
      speaker: null,
      eou: true,
    },
  ];

  it('never reads transcript lines unless the user opts in', async () => {
    render(LiveSessionView);
    toLive();
    frames(...settledLine);
    await screen.findByText(/Hello there/);
    expect(announce.mock.calls.filter(([category]) => category === 'lines')).toEqual([]);
  });

  it('reads the new committed text once Read new lines aloud is on', async () => {
    render(LiveSessionView);
    toLive();
    await fireEvent.click(await screen.findByLabelText(/read new lines aloud/i));
    frames(...settledLine);
    await vi.waitFor(() => expect(announce).toHaveBeenCalledWith('lines', 'Hello there'));
  });

  it('announces a possible match once per speaker, and a relabel', async () => {
    render(LiveSessionView);
    toLive();
    const suggestion = (seq: number, confidence: number) => ({
      type: 'speaker_suggestion',
      speaker: 2,
      profile_uuid: 'p-1',
      confidence,
      band: 'medium',
      margin: 0.1,
      evidence_s: 5,
      seq,
      t: seq,
    });
    dispatchLive({
      type: 'frame',
      frame: { type: 'speaker', seq: 2, t: 2, speaker: 2, first_heard: 0 } as never,
    });
    dispatchLive({ type: 'frame', frame: suggestion(3, 0.8) as never });
    dispatchLive({ type: 'frame', frame: suggestion(4, 0.85) as never });
    await vi.waitFor(() =>
      expect(announce).toHaveBeenCalledWith(
        'status',
        expect.stringMatching(/possible match for speaker 2/i)
      )
    );
    expect(
      announce.mock.calls.filter(([, text]) => /possible match/i.test(String(text)))
    ).toHaveLength(1);

    dispatchLive({
      type: 'frame',
      frame: { type: 'speaker_relabel', seq: 5, t: 5, from: 2, to: 1, reason: 'merge' } as never,
    });
    await vi.waitFor(() =>
      expect(announce).toHaveBeenCalledWith(
        'status',
        expect.stringMatching(/speaker 2 is now speaker 1/i)
      )
    );
  });

  it('rings the badge of the speaker a relabel merged into, briefly', async () => {
    render(LiveSessionView);
    toLive();
    frames(
      { type: 'speaker', speaker: 1, first_heard: 0 },
      { type: 'speaker', speaker: 2, first_heard: 2 },
      { type: 'turn', start: 2, end: 5, speaker: 2, provisional: false },
      {
        type: 'final',
        utt: 1,
        idx: 0,
        words: [{ w: 'Hello', start: 2, end: 2.4, conf: 1 }],
        speaker: null,
        eou: true,
      }
    );
    await screen.findByText(/Hello/);
    const badge = () => screen.getByTestId('live-transcript').querySelector('.speaker-badge');
    expect(badge()?.classList.contains('ring')).toBe(false);

    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    try {
      dispatchLive({
        type: 'frame',
        frame: {
          type: 'speaker_relabel',
          seq: 10,
          t: 6,
          from: 2,
          to: 1,
          reason: 'consolidation',
        } as never,
      });
      await vi.waitFor(() => expect(badge()?.textContent).toMatch(/speaker 1/i));
      await vi.waitFor(() => expect(badge()?.classList.contains('ring')).toBe(true));
      await vi.advanceTimersByTimeAsync(1300);
      await vi.waitFor(() => expect(badge()?.classList.contains('ring')).toBe(false));
    } finally {
      vi.useRealTimers();
    }
  });
});
