/**
 * Word timings for the file page (plan F-a, F-b): `GET /files/{uuid}/segments?include=words`,
 * paged like the transcript, kept beside the segments instead of on them (the page's segment
 * state is the single representation, #352, and words are display-only).
 *
 * Each entry remembers the text its offsets index. A segment edited since the fetch no longer
 * matches, so `wordsFor` answers `null` and the page falls back to segment-level highlight (the
 * server does the same: stored words that no longer fit the text give null). The index is built
 * lazily per segment, once.
 */
import axiosInstance from '$lib/axios';
import { buildWordIndex, type WordIndex, type WordTuple } from '$lib/transcriptCore/wordIndex';
import { MAX_SEGMENT_PAGE_SIZE } from './segmentSync';
import { redactParams } from './segmentPaging';

interface WordedSegment {
  uuid: string;
  text: string;
  words?: readonly WordTuple[] | null;
  /** The engine could not re-time this segment after an edit (the server's marker). */
  words_not_realigned?: boolean;
}

interface Entry {
  text: string;
  words: readonly WordTuple[];
  index?: WordIndex | null;
}

export interface WordTimings {
  /** The word index for a segment, or `null` when it has none or its text changed. */
  indexFor(uuid: string, text: string): WordIndex | null;
  /**
   * Whether the segment was edited and its word timings could not be recomputed, for the text
   * the marker was fetched with. Word highlighting is then off for it (the segment-level
   * highlight stands), which the page says.
   */
  notRealigned(uuid: string, text: string): boolean;
  readonly size: number;
}

export function createWordTimings(segments: readonly WordedSegment[]): WordTimings {
  const entries = new Map<string, Entry>();
  const unaligned = new Map<string, string>();
  for (const s of segments) {
    if (s.words && s.words.length > 0) entries.set(s.uuid, { text: s.text, words: s.words });
    else if (s.words_not_realigned) unaligned.set(s.uuid, s.text);
  }
  return {
    get size() {
      return entries.size;
    },
    indexFor(uuid, text) {
      const entry = entries.get(uuid);
      if (!entry || entry.text !== text) return null;
      entry.index ??= buildWordIndex(entry.text, entry.words);
      return entry.index;
    },
    notRealigned(uuid, text) {
      return unaligned.get(uuid) === text;
    },
  };
}

export interface FetchWordTimingsOptions {
  fileId: string;
  showOriginal: boolean;
  signal?: AbortSignal;
}

/** Every page of the file's segments with their words, merged into one `WordTimings`. */
export async function fetchWordTimings(options: FetchWordTimingsOptions): Promise<WordTimings> {
  const { fileId, showOriginal, signal } = options;
  const collected: WordedSegment[] = [];
  for (let offset = 0; ; offset = collected.length) {
    const response = await axiosInstance.get(`/files/${fileId}/segments`, {
      params: {
        include: 'words',
        segment_limit: MAX_SEGMENT_PAGE_SIZE,
        segment_offset: offset,
        ...redactParams(showOriginal),
      },
      signal,
    });
    const page: WordedSegment[] = response.data?.transcript_segments ?? [];
    collected.push(...page);
    const total: number = response.data?.total_segments ?? 0;
    if (page.length === 0 || offset + page.length >= total) break;
  }
  return createWordTimings(collected);
}
