/** Server frames for the live transcript tests, with strictly increasing `seq`. */
import type { ServerFrame } from '$lib/live/generated/protocol';
import type { Word } from '$lib/live/generated/protocol';

type Frame<T extends ServerFrame['type']> = Extract<ServerFrame, { type: T }>;
export type Body<T extends ServerFrame['type']> = Omit<Frame<T>, 'seq' | 't'>;

let seq = 0;
export function frame<T extends ServerFrame['type']>(body: Body<T>): ServerFrame {
  seq += 1;
  return { seq, t: seq, ...body } as unknown as ServerFrame;
}

export const word = (w: string, start: number, end: number): Word => ({ w, start, end, conf: 0.9 });
export const PROFILE = '11111111-1111-4111-8111-111111111111';
export const OTHER_PROFILE = '22222222-2222-4222-8222-222222222222';

export function ready(
  identityDisplay: 'name_unconfirmed' | 'suggestion_only' = 'name_unconfirmed'
) {
  return frame<'ready'>({
    type: 'ready',
    session_uuid: 's',
    engine: 'parakeet',
    engine_reason: 'requested',
    model: 'm',
    tick_ms: 160,
    commit_policy: 'local_agreement2',
    latency_class: 'medium',
    voiceprints: 'ready',
    identity_display: identityDisplay,
    captions: 'live',
    limits: { max_s: 7200, max_frame_ms: 200, send_buffer_ms: 2000 },
  });
}
