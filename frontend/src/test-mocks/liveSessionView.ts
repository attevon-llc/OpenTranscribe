/** The session, the `ready` frame and the steps into a live session that the view's tests share. */
import type { LiveSessionCreated } from '$lib/api/live';
import { dispatchLive } from '$stores/live/liveSession';

export const session: LiveSessionCreated = {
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

export const ready = {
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

/** Requests a session, has it created and has the engine say `ready`. */
export function toLive() {
  dispatchLive({ type: 'start_requested' });
  dispatchLive({ type: 'session_created', session });
  dispatchLive({ type: 'frame', frame: ready });
}
