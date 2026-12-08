/**
 * The state machine of one live transcription session (plan 14.3).
 *
 *   idle -> requesting -> connecting -> live <-> recording_only -> ending -> refining -> ended
 *                 \____________ any phase ____________/ -> error
 *
 * `liveReducer` is pure: the controller (`$lib/live/sessionController`) turns user actions, API
 * replies, socket frames and capture callbacks into `LiveEvent`s and dispatches them here. An
 * event that does not belong to the current phase is ignored instead of throwing, because
 * sockets and timers deliver late.
 */
import { get, writable } from 'svelte/store';
import type { LiveSessionCreated } from '$lib/api/live';
import type { ServerFrame } from '$lib/live/generated/protocol';
import {
  confirmIdentity,
  dismissSuggestion,
  emptyTranscript,
  markOutOfSync,
  reduceTranscript,
  type TranscriptState,
} from '$lib/live/transcriptModel';

export type LivePhase =
  | 'idle'
  | 'requesting'
  | 'connecting'
  | 'live'
  | 'recording_only'
  | 'ending'
  | 'refining'
  | 'ended'
  | 'error';

type Frame<T extends ServerFrame['type']> = Extract<ServerFrame, { type: T }>;

export type LiveFailure =
  | { kind: 'microphone_denied' }
  | { kind: 'no_microphone' }
  | { kind: 'refused'; code: string | null }
  | { kind: 'session_cap' }
  | { kind: 'engine_not_offered' }
  | { kind: 'no_slot'; retryAfterS: number | null }
  | { kind: 'busy'; reason: Frame<'busy'>['reason']; retryAfterMs: number }
  | { kind: 'engine_error'; code: string; message: string }
  | { kind: 'socket_lost'; code: number }
  | { kind: 'token_invalid' }
  | { kind: 'revoked' }
  | { kind: 'origin_not_allowed' }
  | { kind: 'client_lost' }
  | { kind: 'protocol'; code: number }
  | { kind: 'unknown' };

export type LiveNotice =
  | { kind: 'degraded'; what: Frame<'degraded'>['what']; from: number | null; to: number | null }
  | { kind: 'error'; code: string; message: string };

export interface LiveEnded {
  reason: Frame<'ended'>['reason'];
  durationS: number;
  fileUuid: string;
  finalWords: number;
}

export interface PendingIdentity {
  speaker: number;
  profileUuid: string;
}

export interface LiveSessionState {
  phase: LivePhase;
  session: LiveSessionCreated | null;
  ready: Frame<'ready'> | null;
  transcript: TranscriptState;
  voiceprints: { state: Frame<'voiceprints'>['state']; profiles: number } | null;
  notices: readonly LiveNotice[];
  failure: LiveFailure | null;
  ended: LiveEnded | null;
  /** The browser's own recording of the session, kept for `/recover` after a lost socket. */
  backup: Blob | null;
  /** The server is behind on saving the recording; the browser holds a backup meanwhile. */
  archiveDelayed: boolean;
  /** Part of the recording could not be saved on the server. Sticky: it survives `ended`, and the backup is then never discarded. */
  archiveLost: boolean;
  /** Peak level of the latest 40 ms frame, 0..1. */
  level: number;
  /** Choices confirmed in the page, written through the API once the draft exists (`$lib/live/applyIdentities`). */
  pendingIdentities: readonly PendingIdentity[];
}

export type LiveEvent =
  | { type: 'start_requested' }
  | { type: 'session_created'; session: LiveSessionCreated }
  | { type: 'frame'; frame: ServerFrame }
  | { type: 'level'; level: number }
  | { type: 'recording_only' }
  | { type: 'out_of_sync' }
  | { type: 'stop_requested' }
  | { type: 'socket_closed'; code: number; expected: boolean }
  | { type: 'failed'; failure: LiveFailure }
  | { type: 'backup_ready'; backup: Blob }
  | { type: 'refined' }
  | { type: 'identity_confirmed'; speaker: number; profileUuid: string }
  | { type: 'identities_applied'; applied: readonly PendingIdentity[] }
  | { type: 'suggestion_dismissed'; speaker: number; profileUuid: string }
  | { type: 'reset' };

export const idleLiveSession = (): LiveSessionState => ({
  phase: 'idle',
  session: null,
  ready: null,
  transcript: emptyTranscript(),
  voiceprints: null,
  notices: [],
  failure: null,
  ended: null,
  backup: null,
  archiveDelayed: false,
  archiveLost: false,
  level: 0,
  pendingIdentities: [],
});

const RUNNING: readonly LivePhase[] = ['connecting', 'live', 'recording_only'];
const OPEN_SESSION: readonly LivePhase[] = [...RUNNING, 'ending'];

const failWith = (state: LiveSessionState, failure: LiveFailure): LiveSessionState => ({
  ...state,
  phase: 'error',
  failure,
});

/** Failure for a socket that closed while the session was still wanted. */
function failureForClose(code: number): LiveFailure {
  switch (code) {
    case 1013:
      return { kind: 'busy', reason: 'live_slots', retryAfterMs: 0 };
    case 4003:
      return { kind: 'token_invalid' };
    case 4004:
      return { kind: 'revoked' };
    case 4403:
      return { kind: 'origin_not_allowed' };
    case 4408:
      return { kind: 'client_lost' };
    case 4400:
    case 4413:
    case 4429:
      return { kind: 'protocol', code };
    default:
      return { kind: 'socket_lost', code };
  }
}

function refine(state: LiveSessionState, ended: LiveEnded): LiveSessionState {
  return { ...state, phase: 'refining', ended, level: 0 };
}

type FrameHandlers = {
  [K in ServerFrame['type']]?: (state: LiveSessionState, frame: Frame<K>) => LiveSessionState;
};

const inOpenSession = (state: LiveSessionState) => OPEN_SESSION.includes(state.phase);

/** Frames that change the session rather than the transcript; the rest go to the transcript. */
const FRAME_HANDLERS: FrameHandlers = {
  ready: (state, frame) =>
    state.phase === 'connecting'
      ? {
          ...state,
          phase: 'live',
          ready: frame,
          transcript: reduceTranscript(state.transcript, frame),
        }
      : state,
  busy: (state, frame) =>
    inOpenSession(state)
      ? failWith(state, { kind: 'busy', reason: frame.reason, retryAfterMs: frame.retry_after_ms })
      : state,
  error: (state, frame) => {
    if (!inOpenSession(state)) return state;
    if (frame.fatal)
      return failWith(state, { kind: 'engine_error', code: frame.code, message: frame.message });
    const notice: LiveNotice = { kind: 'error', code: frame.code, message: frame.message };
    return { ...state, notices: [...state.notices, notice] };
  },
  ended: (state, frame) =>
    inOpenSession(state)
      ? refine(state, {
          reason: frame.reason,
          durationS: frame.duration_s,
          fileUuid: frame.file_uuid,
          finalWords: frame.final_words,
        })
      : state,
  degraded: (state, frame) => {
    const what = frame.what;
    const lost = state.archiveLost || what === 'archive_lost';
    return {
      ...state,
      archiveLost: lost,
      archiveDelayed: !lost && (state.archiveDelayed || what === 'archive_delayed'),
      notices: [
        ...state.notices,
        { kind: 'degraded', what: frame.what, from: frame.from ?? null, to: frame.to ?? null },
      ],
    };
  },
  recovered: (state, frame) =>
    frame.what === 'archive_delayed' ? { ...state, archiveDelayed: false } : state,
  voiceprints: (state, frame) => ({
    ...state,
    voiceprints: { state: frame.state, profiles: frame.profiles },
  }),
  clock: (state) => state,
  speaker_relabel: (state, frame) => ({
    ...state,
    transcript: reduceTranscript(state.transcript, frame),
    pendingIdentities: state.pendingIdentities.map((p) =>
      p.speaker === frame.from ? { ...p, speaker: frame.to } : p
    ),
  }),
};

function applyFrame(state: LiveSessionState, frame: ServerFrame): LiveSessionState {
  const handler = FRAME_HANDLERS[frame.type] as
    | ((s: LiveSessionState, f: ServerFrame) => LiveSessionState)
    | undefined;
  if (handler) return handler(state, frame);
  return { ...state, transcript: reduceTranscript(state.transcript, frame) };
}

type EventHandlers = {
  [K in LiveEvent['type']]: (
    state: LiveSessionState,
    event: Extract<LiveEvent, { type: K }>
  ) => LiveSessionState;
};

function closeSocket(state: LiveSessionState, code: number, expected: boolean): LiveSessionState {
  if (state.phase === 'ending' && expected && state.session) {
    return refine(state, {
      reason: 'client_stop',
      durationS: 0,
      fileUuid: state.session.file_uuid,
      finalWords: 0,
    });
  }
  return inOpenSession(state) ? failWith(state, failureForClose(code)) : state;
}

const EVENT_HANDLERS: EventHandlers = {
  start_requested: (state) =>
    ['idle', 'error', 'ended'].includes(state.phase)
      ? { ...idleLiveSession(), phase: 'requesting' }
      : state,
  session_created: (state, event) =>
    state.phase === 'requesting'
      ? { ...state, phase: 'connecting', session: event.session }
      : state,
  frame: (state, event) => applyFrame(state, event.frame),
  level: (state, event) => ({ ...state, level: event.level }),
  out_of_sync: (state) => ({ ...state, transcript: markOutOfSync(state.transcript) }),
  recording_only: (state) =>
    state.phase === 'live' ? { ...state, phase: 'recording_only' } : state,
  stop_requested: (state) =>
    RUNNING.includes(state.phase) ? { ...state, phase: 'ending' } : state,
  socket_closed: (state, event) => closeSocket(state, event.code, event.expected),
  failed: (state, event) =>
    state.phase === 'requesting' || inOpenSession(state) ? failWith(state, event.failure) : state,
  backup_ready: (state, event) => ({ ...state, backup: event.backup }),
  refined: (state) => (state.phase === 'refining' ? { ...state, phase: 'ended' } : state),
  identity_confirmed: (state, event) => ({
    ...state,
    transcript: confirmIdentity(state.transcript, event.speaker, event.profileUuid),
    pendingIdentities: [
      ...state.pendingIdentities.filter((p) => p.speaker !== event.speaker),
      { speaker: event.speaker, profileUuid: event.profileUuid },
    ],
  }),
  identities_applied: (state, event) => ({
    ...state,
    pendingIdentities: state.pendingIdentities.filter(
      (p) => !event.applied.some((a) => a.speaker === p.speaker && a.profileUuid === p.profileUuid)
    ),
  }),
  suggestion_dismissed: (state, event) => ({
    ...state,
    transcript: dismissSuggestion(state.transcript, event.speaker, event.profileUuid),
  }),
  reset: () => idleLiveSession(),
};

export function liveReducer(state: LiveSessionState, event: LiveEvent): LiveSessionState {
  const handler = EVENT_HANDLERS[event.type] as (
    s: LiveSessionState,
    e: LiveEvent
  ) => LiveSessionState;
  return handler(state, event);
}

export const liveSession = writable<LiveSessionState>(idleLiveSession());

export function dispatchLive(event: LiveEvent): void {
  liveSession.update((state) => liveReducer(state, event));
}

export const currentLiveSession = (): LiveSessionState => get(liveSession);
