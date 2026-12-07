/**
 * Pure logic for the speaker timeline under the player: hit-testing, sub-row stacking and
 * the "jump to this speaker's next turn" targets. The turns come ready-made from
 * `GET /files/{uuid}/speaker-timeline` (merged per speaker server-side), so nothing here
 * derives speakers from segments.
 */
import axiosInstance from '$lib/axios';

/** `[start_s, end_s, ordinal]`, sorted by start. */
export type Turn = [number, number, number];

export interface SpeakerTimelineData {
  duration_s: number;
  speakers: { uuid: string; ordinal: number; first_start_s: number; talk_s: number }[];
  turns: Turn[];
}

export type JumpKind = 'next' | 'prev' | 'first' | 'last';

/** Previous jumps to the start of the current turn unless it began less than this ago. */
const PREV_GRACE_S = 0.5;
const NEXT_GRACE_S = 0.05;
/** How far back a hit-test looks for a long turn that an overlapping one started after. */
const OVERLAP_LOOKBACK = 64;

export async function fetchSpeakerTimeline(
  fileUuid: string,
  signal?: AbortSignal
): Promise<SpeakerTimelineData> {
  const { data } = await axiosInstance.get<SpeakerTimelineData>(
    `/files/${fileUuid}/speaker-timeline`,
    { signal }
  );
  return data;
}

/** Index of the last turn starting at or before `time` (binary search), or -1. */
function lastStartingAtOrBefore(turns: Turn[], time: number): number {
  let lo = 0;
  let hi = turns.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if ((turns[mid]?.[0] ?? Infinity) <= time) {
      found = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return found;
}

/** The turn covering `time`, preferring `ordinal`'s when turns overlap; -1 in a gap. */
export function turnIndexAt(turns: Turn[], time: number, ordinal?: number): number {
  const last = lastStartingAtOrBefore(turns, time);
  let fallback = -1;
  for (let i = last; i >= 0 && i > last - OVERLAP_LOOKBACK; i--) {
    const turn = turns[i];
    if (!turn || turn[1] <= time) continue;
    if (ordinal === undefined || turn[2] === ordinal) return i;
    if (fallback < 0) fallback = i;
  }
  return ordinal === undefined ? -1 : fallback;
}

/** Greedy sub-row per turn so overlapping speech stacks instead of hiding. */
export function assignRows(turns: Turn[]): { rows: number[]; count: number } {
  const rowEnds: number[] = [];
  const rows = turns.map(([start, end]) => {
    let row = rowEnds.findIndex((rowEnd) => rowEnd <= start);
    if (row < 0) row = rowEnds.length;
    rowEnds[row] = end;
    return row;
  });
  return { rows, count: Math.max(1, rowEnds.length) };
}

/** Start time to seek to, or null when there is no such turn. `ordinal` null means any speaker. */
export function jumpTarget(
  turns: Turn[],
  time: number,
  kind: JumpKind,
  ordinal: number | null = null
): number | null {
  const mine = (turn: Turn) => ordinal === null || turn[2] === ordinal;
  const starts = turns.filter(mine).map((turn) => turn[0]);
  if (starts.length === 0) return null;
  switch (kind) {
    case 'first':
      return starts[0] ?? null;
    case 'last':
      return starts.at(-1) ?? null;
    case 'next':
      return starts.find((start) => start > time + NEXT_GRACE_S) ?? null;
    case 'prev':
      return [...starts].reverse().find((start) => start < time - PREV_GRACE_S) ?? null;
  }
}
