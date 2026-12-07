/**
 * How a speaker is named on screen (plan 3.5, principle P3): "Speaker n" until a person is
 * shown, and a person is shown only as an identity (unconfirmed until the user confirms it).
 * A SUGGESTION never reaches a label: it lives on the speaker card with Confirm / Dismiss.
 */
import type { SpeakerChip, TranscriptState, Turn } from '$lib/live/transcriptModel';

export type BadgeState = 'generic' | 'confirmed' | 'unconfirmed' | 'pending';

export interface SpeakerDisplay {
  label: string;
  state: BadgeState;
}

/**
 * `names` maps `profile_uuid` to the name the API gave; a profile the user cannot see (or one
 * not loaded yet) has no entry and the speaker stays generic.
 */
export function describeSpeaker(
  chip: SpeakerChip | undefined,
  names: ReadonlyMap<string, string>,
  generic: string
): SpeakerDisplay {
  const identity = chip?.identity;
  const name = identity ? names.get(identity.profileUuid) : undefined;
  if (identity && name) {
    return { label: name, state: identity.confirmed ? 'confirmed' : 'unconfirmed' };
  }
  return { label: generic, state: 'generic' };
}

/** Seconds of speech per speaker number: the sum of the durations of its turns. */
export function talkTimes(turns: readonly Turn[]): Map<number, number> {
  const out = new Map<number, number>();
  for (const turn of turns) {
    out.set(turn.speaker, (out.get(turn.speaker) ?? 0) + Math.max(0, turn.end - turn.start));
  }
  return out;
}

/** The speaker whose latest turn ends within `windowS` of `now`, i.e. is talking right now. */
export function speakingNow(state: TranscriptState, now: number, windowS = 0.8): number | null {
  let latest: Turn | null = null;
  for (const turn of state.turns) {
    if (!latest || turn.end >= latest.end) latest = turn;
  }
  return latest && now - latest.end <= windowS && latest.start <= now ? latest.speaker : null;
}
