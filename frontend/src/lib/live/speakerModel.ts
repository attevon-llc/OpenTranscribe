/**
 * Speaker chips of the live view: which generic number is heard, and what the engine thinks it
 * knows about who it is.
 *
 * The engine never sends a name, only `profile_uuid`s (plan 3.4); the page resolves them through
 * the API. Voiceprint matches are never auto-applied: an identity is "unconfirmed" until the
 * user confirms it, and under `identity_display = suggestion_only` every match, whatever its
 * band, is only a suggestion with Confirm / Dismiss.
 */
import type { ServerFrame } from '$lib/live/generated/protocol';

type Frame<T extends ServerFrame['type']> = Extract<ServerFrame, { type: T }>;

export type IdentityDisplay = Frame<'ready'>['identity_display'];

export interface SpeakerIdentity {
  profileUuid: string;
  confidence: number;
  /** True only after the user confirmed it; an engine match is always shown unconfirmed. */
  confirmed: boolean;
}

export interface SpeakerSuggestion {
  profileUuid: string;
  confidence: number;
  band: 'high' | 'medium';
  margin: number;
  evidenceS: number;
}

export interface SpeakerChip {
  speaker: number;
  firstHeard: number;
  identity: SpeakerIdentity | null;
  suggestion: SpeakerSuggestion | null;
}

export interface SpeakerState {
  speakers: Readonly<Record<number, SpeakerChip>>;
  /** `"<speaker>:<profile_uuid>"` of suggestions the user dismissed. */
  dismissed: readonly string[];
}

export const emptySpeakers = (): SpeakerState => ({ speakers: {}, dismissed: [] });

const dismissKey = (speaker: number, profileUuid: string) => `${speaker}:${profileUuid}`;

function chip(state: SpeakerState, speaker: number, firstHeard: number): SpeakerChip {
  return state.speakers[speaker] ?? { speaker, firstHeard, identity: null, suggestion: null };
}

function withChip(state: SpeakerState, next: SpeakerChip): SpeakerState {
  return { ...state, speakers: { ...state.speakers, [next.speaker]: next } };
}

export function addSpeaker(state: SpeakerState, speaker: number, firstHeard: number): SpeakerState {
  const existing = state.speakers[speaker];
  if (existing)
    return withChip(state, { ...existing, firstHeard: Math.min(existing.firstHeard, firstHeard) });
  return withChip(state, chip(state, speaker, firstHeard));
}

/** `from` becomes `to`: the chip merges, keeping `to`'s identity and the earliest first_heard. */
export function relabelSpeaker(state: SpeakerState, from: number, to: number): SpeakerState {
  const source = state.speakers[from];
  if (from === to || !source) return state;
  const target = state.speakers[to];
  const { [from]: _gone, ...rest } = state.speakers;
  const merged: SpeakerChip = target
    ? {
        ...target,
        firstHeard: Math.min(target.firstHeard, source.firstHeard),
        identity: target.identity ?? source.identity,
        suggestion: target.suggestion ?? source.suggestion,
      }
    : { ...source, speaker: to };
  const dismissed = state.dismissed.map((key) =>
    key.startsWith(`${from}:`) ? dismissKey(to, key.slice(`${from}:`.length)) : key
  );
  return { speakers: { ...rest, [to]: merged }, dismissed };
}

export function setSuggestion(
  state: SpeakerState,
  event: Pick<
    Frame<'speaker_suggestion'>,
    'speaker' | 'profile_uuid' | 'confidence' | 'band' | 'margin' | 'evidence_s'
  >,
  firstHeard: number
): SpeakerState {
  if (state.dismissed.includes(dismissKey(event.speaker, event.profile_uuid))) return state;
  const current = chip(state, event.speaker, firstHeard);
  if (current.identity?.confirmed && current.identity.profileUuid === event.profile_uuid)
    return state;
  return withChip(state, {
    ...current,
    suggestion: {
      profileUuid: event.profile_uuid,
      confidence: event.confidence,
      band: event.band,
      margin: event.margin,
      evidenceS: event.evidence_s,
    },
  });
}

/** An engine identity: a name only where `identity_display` allows it, else a suggestion. */
export function setIdentity(
  state: SpeakerState,
  display: IdentityDisplay,
  event: Pick<Frame<'speaker_identity'>, 'speaker' | 'profile_uuid' | 'confidence'>,
  firstHeard: number
): SpeakerState {
  if (display === 'suggestion_only') {
    return setSuggestion(state, { ...event, band: 'high', margin: 0, evidence_s: 0 }, firstHeard);
  }
  const current = chip(state, event.speaker, firstHeard);
  if (current.identity?.confirmed) return state;
  return withChip(state, {
    ...current,
    identity: { profileUuid: event.profile_uuid, confidence: event.confidence, confirmed: false },
    suggestion: null,
  });
}

export function withdrawIdentity(
  state: SpeakerState,
  event: Pick<Frame<'speaker_identity_withdrawn'>, 'speaker' | 'profile_uuid' | 'reason'>
): SpeakerState {
  const current = state.speakers[event.speaker];
  if (!current) return state;
  const identity = current.identity;
  const dropIdentity =
    identity?.profileUuid === event.profile_uuid &&
    (!identity.confirmed || event.reason === 'profile_deleted');
  const dropSuggestion = current.suggestion?.profileUuid === event.profile_uuid;
  if (!dropIdentity && !dropSuggestion) return state;
  return withChip(state, {
    ...current,
    identity: dropIdentity ? null : identity,
    suggestion: dropSuggestion ? null : current.suggestion,
  });
}

/** The user said yes (after `PUT /api/speakers/...` succeeded, or locally before the draft exists). */
export function confirmSpeakerIdentity(
  state: SpeakerState,
  speaker: number,
  profileUuid: string
): SpeakerState {
  const current = state.speakers[speaker];
  if (!current) return state;
  const known = current.identity?.profileUuid === profileUuid ? current.identity : null;
  const suggested = current.suggestion?.profileUuid === profileUuid ? current.suggestion : null;
  const confidence = known?.confidence ?? suggested?.confidence ?? 0;
  return withChip(state, {
    ...current,
    identity: { profileUuid, confidence, confirmed: true },
    suggestion: suggested ? null : current.suggestion,
  });
}

export function dismissSpeakerSuggestion(
  state: SpeakerState,
  speaker: number,
  profileUuid: string
): SpeakerState {
  const current = state.speakers[speaker];
  const dismissed = [...state.dismissed, dismissKey(speaker, profileUuid)];
  if (!current || current.suggestion?.profileUuid !== profileUuid) return { ...state, dismissed };
  return { ...withChip(state, { ...current, suggestion: null }), dismissed };
}
