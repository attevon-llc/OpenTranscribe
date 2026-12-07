/**
 * Writes the identities the user confirmed during a live session onto the saved file.
 *
 * A live speaker is only a number until the session hands off. The draft names the speakers
 * `SPEAKER_NN` in number order (`backend/app/services/live/draft.py`, `speaker_label`), so a
 * confirmed `(speaker, profile)` pair becomes a rename of the file's speaker row with that label,
 * through the normal `PUT /api/speakers/{uuid}`. Nothing here decides who a speaker is: every
 * pair came from a click (`liveSession.pendingIdentities`).
 */
import type { PendingIdentity } from '$stores/liveSession';

export interface FileSpeaker {
  uuid: string;
  /** The diarizer's label, `SPEAKER_NN`; never rewritten by a rename. */
  name: string;
}

/** The two calls the write needs, injected so the policy is testable without a network. */
export interface IdentityWriter {
  listSpeakers(fileUuid: string): Promise<FileSpeaker[]>;
  nameSpeaker(speakerUuid: string, displayName: string): Promise<void>;
}

export interface ApplyResult {
  applied: PendingIdentity[];
  /** Choices still to apply: no draft row yet, or the write failed. A later attempt retries them. */
  pending: PendingIdentity[];
  /** The subset of `pending` that was tried and refused, worth telling the user about. */
  failed: PendingIdentity[];
}

/** The draft's label for a live speaker number (`SPEAKER_00`, `SPEAKER_01`, ...). */
export function draftSpeakerLabel(speaker: number): string {
  return `SPEAKER_${String(speaker).padStart(2, '0')}`;
}

async function writeOne(
  api: IdentityWriter,
  row: FileSpeaker,
  name: string | undefined
): Promise<boolean> {
  if (!name) return false;
  try {
    await api.nameSpeaker(row.uuid, name);
    return true;
  } catch {
    return false;
  }
}

/**
 * Apply every pending choice that has a draft row. `names` maps `profile_uuid` to the profile
 * name the page already loaded. A choice with no row yet stays pending without being counted as
 * a failure: the draft may simply not be saved yet.
 */
export async function applyPendingIdentities(
  api: IdentityWriter,
  fileUuid: string,
  pending: readonly PendingIdentity[],
  names: ReadonlyMap<string, string>
): Promise<ApplyResult> {
  const result: ApplyResult = { applied: [], pending: [], failed: [] };
  if (pending.length === 0) return result;

  const rows = new Map((await api.listSpeakers(fileUuid)).map((r) => [r.name, r]));
  for (const choice of pending) {
    const row = rows.get(draftSpeakerLabel(choice.speaker));
    if (!row) {
      result.pending.push(choice);
      continue;
    }
    if (await writeOne(api, row, names.get(choice.profileUuid))) {
      result.applied.push(choice);
    } else {
      result.pending.push(choice);
      result.failed.push(choice);
    }
  }
  return result;
}
