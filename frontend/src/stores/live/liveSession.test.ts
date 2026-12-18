import { describe, expect, it } from 'vitest';
import type { ServerFrame } from '$lib/live/generated/protocol';
import type { LiveSessionCreated } from '$lib/api/live';
import {
  idleLiveSession,
  liveReducer,
  type LiveEvent,
  type LiveSessionState,
} from '$stores/live/liveSession';

const session: LiveSessionCreated = {
  session_uuid: 's-1',
  file_uuid: 'f-1',
  ws_url: '/engine/e/v1/live',
  subprotocol: 'ot-live.v1',
  token: 'jws',
  token_expires_at: '2026-12-06T12:00:00Z',
  engine_id: 'e',
  engines_available: ['parakeet'],
  identity_display: 'name_unconfirmed',
  captions: 'live',
  max_duration_s: 7200,
};

// `ready` is always the first frame of a session, so it takes sequence number 0.5 and every other
// frame a later one, whatever order the helpers are evaluated in.
let seq = 0;
function serverFrame(body: Record<string, unknown>, at?: number): LiveEvent {
  seq += 1;
  const n = at ?? seq;
  return { type: 'frame', frame: { seq: n, t: n, ...body } as unknown as ServerFrame };
}

const readyFrame = () =>
  serverFrame(
    {
      type: 'ready',
      session_uuid: 's-1',
      engine: 'parakeet',
      engine_reason: 'requested',
      model: 'parakeet-tdt',
      tick_ms: 160,
      commit_policy: 'local_agreement2',
      latency_class: 'medium',
      voiceprints: 'ready',
      identity_display: 'name_unconfirmed',
      captions: 'live',
      limits: { max_s: 7200, max_frame_ms: 200, send_buffer_ms: 2000 },
    },
    0.5
  );

function play(events: LiveEvent[], from: LiveSessionState = idleLiveSession()): LiveSessionState {
  return events.reduce(liveReducer, from);
}

const live = () =>
  play([{ type: 'start_requested' }, { type: 'session_created', session }, readyFrame()]);

describe('phases', () => {
  it('walks idle, requesting, connecting, live', () => {
    expect(play([{ type: 'start_requested' }]).phase).toBe('requesting');
    expect(play([{ type: 'start_requested' }, { type: 'session_created', session }]).phase).toBe(
      'connecting'
    );
    expect(live().phase).toBe('live');
  });

  it('takes the engine facts from ready', () => {
    const state = live();
    expect(state.ready?.engine).toBe('parakeet');
    expect(state.ready?.latency_class).toBe('medium');
    expect(state.transcript.identityDisplay).toBe('name_unconfirmed');
  });

  it('ignores an event that does not belong to the phase', () => {
    expect(play([readyFrame()]).phase).toBe('idle');
    expect(play([{ type: 'session_created', session }]).phase).toBe('idle');
  });

  it('live goes to recording_only on overflow and keeps its transcript', () => {
    const state = play(
      [
        serverFrame({
          type: 'final',
          utt: 1,
          idx: 0,
          words: [{ w: 'hi', start: 0, end: 0.2, conf: 1 }],
          speaker: null,
          eou: false,
        }),
        { type: 'recording_only' },
      ],
      live()
    );
    expect(state.phase).toBe('recording_only');
    expect(state.transcript.utterances).toHaveLength(1);
  });

  it('stop leads to ending, then the ended frame to refining with the file', () => {
    const ending = play([{ type: 'stop_requested' }], live());
    expect(ending.phase).toBe('ending');
    const refining = play(
      [
        serverFrame({
          type: 'ended',
          reason: 'client_stop',
          duration_s: 12.5,
          file_uuid: 'f-1',
          final_words: 40,
        }),
      ],
      ending
    );
    expect(refining.phase).toBe('refining');
    expect(refining.ended).toEqual({
      reason: 'client_stop',
      durationS: 12.5,
      fileUuid: 'f-1',
      finalWords: 40,
    });
  });

  it('a server-side end (max duration) also goes to refining', () => {
    const state = play(
      [
        serverFrame({
          type: 'ended',
          reason: 'max_duration',
          duration_s: 7200,
          file_uuid: 'f-1',
          final_words: 9,
        }),
      ],
      live()
    );
    expect(state.phase).toBe('refining');
    expect(state.ended?.reason).toBe('max_duration');
  });

  it('refined completes the session', () => {
    const state = play(
      [{ type: 'refined' }],
      play(
        [
          { type: 'stop_requested' },
          serverFrame({
            type: 'ended',
            reason: 'client_stop',
            duration_s: 1,
            file_uuid: 'f-1',
            final_words: 1,
          }),
        ],
        live()
      )
    );
    expect(state.phase).toBe('ended');
  });

  it('reset returns to idle from a finished session', () => {
    expect(
      play(
        [{ type: 'reset' }],
        play(
          [{ type: 'refined' }],
          play(
            [
              serverFrame({
                type: 'ended',
                reason: 'idle',
                duration_s: 1,
                file_uuid: 'f-1',
                final_words: 1,
              }),
            ],
            live()
          )
        )
      ).phase
    ).toBe('idle');
  });
});

describe('resync (plan T-1)', () => {
  it('a gap reported by the socket stops live text but not the session', () => {
    const state = play([{ type: 'out_of_sync' }], live());
    expect(state.phase).toBe('live');
    expect(state.transcript.outOfSync).toBe(true);
  });

  it('a final that does not continue its utterance does the same', () => {
    const state = play(
      [
        serverFrame({
          type: 'final',
          utt: 1,
          idx: 4,
          words: [{ w: 'x', start: 0, end: 0.2, conf: 1 }],
          speaker: null,
          eou: false,
        }),
      ],
      live()
    );
    expect(state.phase).toBe('live');
    expect(state.transcript.outOfSync).toBe(true);
    expect(state.transcript.utterances).toHaveLength(0);
  });
});

describe('failures', () => {
  it('a refused start records why', () => {
    const state = play([
      { type: 'start_requested' },
      { type: 'failed', failure: { kind: 'no_slot', retryAfterS: 30 } },
    ]);
    expect(state.phase).toBe('error');
    expect(state.failure).toEqual({ kind: 'no_slot', retryAfterS: 30 });
  });

  it('busy from the engine is an error carrying retry_after_ms', () => {
    const state = play(
      [serverFrame({ type: 'busy', reason: 'live_slots', retry_after_ms: 4000 })],
      play([{ type: 'start_requested' }, { type: 'session_created', session }])
    );
    expect(state.phase).toBe('error');
    expect(state.failure).toEqual({ kind: 'busy', reason: 'live_slots', retryAfterMs: 4000 });
  });

  it('a fatal error frame ends the session in error, a non-fatal one is only noted', () => {
    const fatal = play(
      [serverFrame({ type: 'error', code: 'asr_failed', message: 'x', fatal: true })],
      live()
    );
    expect(fatal.phase).toBe('error');
    const soft = play(
      [serverFrame({ type: 'error', code: 'slow', message: 'y', fatal: false })],
      live()
    );
    expect(soft.phase).toBe('live');
    expect(soft.notices).toContainEqual({ kind: 'error', code: 'slow', message: 'y' });
  });

  it('an unexpected close during the session is socket_lost and keeps the transcript', () => {
    const state = play([{ type: 'socket_closed', code: 1006, expected: false }], live());
    expect(state.phase).toBe('error');
    expect(state.failure).toEqual({ kind: 'socket_lost', code: 1006 });
  });

  it.each([
    [4003, 'token_invalid'],
    [4004, 'revoked'],
    [4403, 'origin_not_allowed'],
    [4408, 'client_lost'],
    [1013, 'busy'],
  ])('close code %i is reported as %s', (code, kind) => {
    const state = play([{ type: 'socket_closed', code, expected: false }], live());
    expect(state.failure?.kind).toBe(kind);
  });

  it('a close after stop without an ended frame still refines the draft', () => {
    const state = play(
      [{ type: 'socket_closed', code: 1000, expected: true }],
      play([{ type: 'stop_requested' }], live())
    );
    expect(state.phase).toBe('refining');
    expect(state.ended?.fileUuid).toBe('f-1');
  });

  it('a close after ended changes nothing', () => {
    const refining = play(
      [
        serverFrame({
          type: 'ended',
          reason: 'client_stop',
          duration_s: 1,
          file_uuid: 'f-1',
          final_words: 1,
        }),
      ],
      live()
    );
    expect(play([{ type: 'socket_closed', code: 1000, expected: true }], refining)).toBe(refining);
  });

  it('keeps the local backup so the page can offer to upload it', () => {
    const blob = new Blob(['x']);
    const state = play(
      [
        { type: 'socket_closed', code: 1006, expected: false },
        { type: 'backup_ready', backup: blob },
      ],
      live()
    );
    expect(state.backup).toBe(blob);
  });
});

describe('notices and meters', () => {
  it('records degraded and voiceprint state changes', () => {
    const state = play(
      [
        serverFrame({ type: 'degraded', what: 'asr_skipped', from: 3, to: 5 }),
        serverFrame({ type: 'voiceprints', state: 'paused', profiles: 12 }),
      ],
      live()
    );
    expect(state.notices).toContainEqual({ kind: 'degraded', what: 'asr_skipped', from: 3, to: 5 });
    expect(state.voiceprints).toEqual({ state: 'paused', profiles: 12 });
  });

  it('shows archive_delayed, and archive_lost replaces it and survives ended', () => {
    const delayed = play([serverFrame({ type: 'degraded', what: 'archive_delayed' })], live());
    expect(delayed.archiveDelayed).toBe(true);
    expect(delayed.archiveLost).toBe(false);
    const lost = play(
      [serverFrame({ type: 'degraded', what: 'archive_lost', from: 4, to: 14 })],
      delayed
    );
    expect(lost.archiveLost).toBe(true);
    expect(lost.archiveDelayed).toBe(false);
    const ended = play(
      [
        { type: 'stop_requested' },
        serverFrame({
          type: 'ended',
          reason: 'client_stop',
          duration_s: 20,
          file_uuid: 'f-1',
          final_words: 3,
        }),
        serverFrame({ type: 'degraded', what: 'archive_delayed' }),
      ],
      lost
    );
    expect(ended.phase).toBe('refining');
    expect(ended.archiveLost).toBe(true);
    expect(ended.archiveDelayed).toBe(false);
  });

  it('clears archive_delayed on recovered and shows it again on the next build-up', () => {
    const delayed = play([serverFrame({ type: 'degraded', what: 'archive_delayed' })], live());
    const caughtUp = play([serverFrame({ type: 'recovered', what: 'archive_delayed' })], delayed);
    expect(caughtUp.archiveDelayed).toBe(false);
    expect(caughtUp.archiveLost).toBe(false);
    const again = play([serverFrame({ type: 'degraded', what: 'archive_delayed' })], caughtUp);
    expect(again.archiveDelayed).toBe(true);
  });

  it('recovered never clears archive_lost or a different degradation', () => {
    const lost = play(
      [serverFrame({ type: 'degraded', what: 'archive_lost', from: 4, to: 14 })],
      live()
    );
    expect(
      play([serverFrame({ type: 'recovered', what: 'archive_delayed' })], lost).archiveLost
    ).toBe(true);
    const delayed = play([serverFrame({ type: 'degraded', what: 'archive_delayed' })], live());
    const other = play([serverFrame({ type: 'recovered', what: 'asr_skipped' })], delayed);
    expect(other.archiveDelayed).toBe(true);
  });

  it('after_session captions leave the transcript empty but speakers appear', () => {
    const state = play([serverFrame({ type: 'speaker', speaker: 1, first_heard: 0.5 })], live());
    expect(state.transcript.utterances).toHaveLength(0);
    expect(Object.keys(state.transcript.speakers)).toEqual(['1']);
  });

  it('tracks the level of the latest frame', () => {
    expect(play([{ type: 'level', level: 0.4 }], live()).level).toBe(0.4);
  });
});

describe('identity choices', () => {
  it('confirming holds the choice until the draft exists', () => {
    const suggested = play(
      [
        serverFrame({ type: 'speaker', speaker: 1, first_heard: 0 }),
        serverFrame({
          type: 'speaker_suggestion',
          speaker: 1,
          profile_uuid: 'p-1',
          confidence: 0.8,
          band: 'medium',
          margin: 0.1,
          evidence_s: 5,
        }),
      ],
      live()
    );
    const confirmed = play(
      [{ type: 'identity_confirmed', speaker: 1, profileUuid: 'p-1' }],
      suggested
    );
    expect(confirmed.transcript.speakers[1]?.identity?.confirmed).toBe(true);
    expect(confirmed.pendingIdentities).toEqual([{ speaker: 1, profileUuid: 'p-1' }]);
  });

  it('dismissing is local only', () => {
    const suggested = play(
      [
        serverFrame({ type: 'speaker', speaker: 1, first_heard: 0 }),
        serverFrame({
          type: 'speaker_suggestion',
          speaker: 1,
          profile_uuid: 'p-1',
          confidence: 0.8,
          band: 'medium',
          margin: 0.1,
          evidence_s: 5,
        }),
      ],
      live()
    );
    const dismissed = play(
      [{ type: 'suggestion_dismissed', speaker: 1, profileUuid: 'p-1' }],
      suggested
    );
    expect(dismissed.transcript.speakers[1]?.suggestion).toBeNull();
    expect(dismissed.pendingIdentities).toEqual([]);
  });

  it('a relabel moves a pending choice to the new number', () => {
    const state = play(
      [
        serverFrame({ type: 'speaker', speaker: 2, first_heard: 0 }),
        { type: 'identity_confirmed', speaker: 2, profileUuid: 'p-1' },
        serverFrame({ type: 'speaker_relabel', from: 2, to: 1, reason: 'consolidation' }),
      ],
      live()
    );
    expect(state.pendingIdentities).toEqual([{ speaker: 1, profileUuid: 'p-1' }]);
  });

  it('drops a pending choice once it has been written to the file, and only that one', () => {
    const state = play(
      [
        serverFrame({ type: 'speaker', speaker: 1, first_heard: 0 }),
        serverFrame({ type: 'speaker', speaker: 2, first_heard: 0 }),
        { type: 'identity_confirmed', speaker: 1, profileUuid: 'p-1' },
        { type: 'identity_confirmed', speaker: 2, profileUuid: 'p-2' },
        { type: 'identities_applied', applied: [{ speaker: 1, profileUuid: 'p-1' }] },
      ],
      live()
    );
    expect(state.pendingIdentities).toEqual([{ speaker: 2, profileUuid: 'p-2' }]);
    expect(state.transcript.speakers[1]?.identity?.confirmed).toBe(true);
  });
});
