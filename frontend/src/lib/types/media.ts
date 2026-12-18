import type { LiveRecordingState } from '$lib/api/live';
import type { FileVoiceprintConsentState } from '$lib/api/privacy';
import type { OverallAnalytics } from '$lib/types/analytics';
/**
 * Where a derived value came from — deliberately NOT specific to dates.
 *
 * Participants, topics and titles are the same shape: a value the system inferred from
 * one of several sources, which may disagree, which the user must be able to see the
 * origin of and override. The next one to ship reuses this type and
 * `ProvenanceField.svelte` rather than inventing a second vocabulary.
 */
export type DerivedSource = 'container' | 'filename' | 'transcript' | 'llm' | 'manual' | 'none';

interface DerivedCandidate {
  source: DerivedSource;
  date?: string | null;
  confidence?: number | null;
  /** What the source actually said — the matched filename substring, the spoken phrase. */
  evidence?: string | null;
}

export interface DerivedFieldProvenance {
  source: DerivedSource;
  /** Ordinal, not a calibrated probability. Ranks forms within a source. */
  confidence?: number | null;
  /** A human entered this. It outranks every derived source permanently. */
  locked: boolean;
  /** Two or more sources named different days — shown, never silently resolved. */
  conflict: boolean;
  /** Every observation, winner and losers alike, so a disagreement is inspectable. */
  candidates: DerivedCandidate[];
}

/**
 * Shared media file types used across gallery components.
 */
import type { HoldSummary } from '$lib/types/hold';
import type { Tag } from '$lib/types/tag';
import type { AudioStream } from '$lib/fileDetail/audioTracks';

/**
 * Every value of the backend `FileStatus` enum (`backend/app/core/enums.py`).
 *
 * Hand-maintained mirror — there is no codegen and no `openapi-typescript`, so nothing
 * detects drift but `media.status.test.ts`, which pins this list. Add new statuses to
 * both, and audit `switch`/`if` chains over status when you do.
 */
export type MediaFileStatus =
  | 'pending'
  | 'queued'
  | 'downloading'
  | 'processing'
  | 'completed'
  | 'error'
  | 'cancelling'
  | 'cancelled'
  | 'orphaned'
  | 'quarantined';

/**
 * Every value of the backend `UserErrorReason` enum
 * (`backend/app/services/transcription/error_categorization_service.py`) — the user-facing error
 * vocabulary carried on the wire as `error_reason`. GH #960: this is the closed set
 * `$lib/i18n/mediaErrors.ts`'s `Record<MediaErrorReason, string>` is exhaustive over, so a
 * backend reason with no translated copy fails the frontend build rather than rendering a
 * raw key. Hand-maintained mirror, no codegen — keep in sync with the backend enum.
 */
export type MediaErrorReason =
  | 'file_quality'
  | 'no_audio_track'
  | 'empty_file'
  | 'no_speech'
  | 'format_issue'
  | 'processing_error'
  | 'network_error'
  | 'permission_error'
  | 'interrupted'
  | 'diarization_not_configured'
  | 'pipeline_not_runnable'
  | 'live_recording_failed'
  | 'unclassified';

export interface MediaFile {
  uuid: string;
  /**
   * Authoritative takedown flag (issue #576 §B.3) — honour this over `status`
   * when rendering the quarantine badge. A file quarantined mid-pipeline can
   * have `status` overwritten to a terminal value by a running task
   * (issue #824's documented residual gap) while this flag stays correct.
   */
  is_quarantined?: boolean;
  /** Who holds the file under a legal hold (issue #1276); on list rows too since v0.7.0, never with uuids. */
  hold?: HoldSummary;
  filename: string;
  status: MediaFileStatus;
  upload_time: string;
  duration?: number;
  file_size?: number;
  content_type?: string;
  /** `import`: a transcript with no media (see `$lib/media/hasPlayableMedia`); absent: an upload. */
  source_kind?: string | null;
  summary?: string;
  file_hash?: string;
  thumbnail_url?: string;
  // Whether the caller may permanently delete this file (owner, org admin of its
  // organization, or platform admin). Set by the gallery list; absent elsewhere.
  can_delete?: boolean | null;
  // Whether the CALLER has hidden this file from their own views (issue #1102). Set by the
  // gallery and collection lists; never reflects another user's choice.
  is_hidden?: boolean | null;

  // Formatted fields from backend
  formatted_duration?: string;
  formatted_upload_date?: string;
  formatted_file_age?: string;
  formatted_file_size?: string;
  display_status?: string;
  status_badge_class?: string;

  // Error handling fields from backend
  error_reason?: MediaErrorReason | string;
  error_suggestions?: string[];
  user_message?: string;
  is_retryable?: boolean;

  // Technical metadata
  media_format?: string;
  codec?: string;
  resolution_width?: number;
  resolution_height?: number;
  frame_rate?: number;
  frame_count?: number;
  aspect_ratio?: string;

  // Audio specs
  audio_channels?: number;
  audio_sample_rate?: number;
  audio_bit_depth?: number;

  // Audio tracks of the container (#1263). `audio_stream_index` is the track chosen for
  // transcription; absent/null = the first.
  audio_streams?: AudioStream[] | null;
  audio_stream_index?: number | null;

  // Creation info
  creation_date?: string;
  last_modified_date?: string;

  // When the recording actually happened — distinct from upload_time (when the bytes
  // arrived) and from creation_date (what the container claims). NEVER render this
  // without its provenance: a derived date whose origin the user cannot see, and cannot
  // correct, is worse than no date at all.
  recorded_date?: string | null;
  recorded_date_provenance?: DerivedFieldProvenance | null;
  device_make?: string;
  device_model?: string;

  // Content info
  title?: string;
  author?: string;
  description?: string;
  language?: string;

  // Speaker summary from backend
  speaker_summary?: {
    count: number;
    primary_speakers: string[];
  };

  // Diarization
  diarization_disabled?: boolean;
}

/**
 * One row of how a file was processed (#1229), mirroring `schemas/processing_provenance.py:
 * ProcessingStepOut`. Display-ready: `provider_display` is pre-formatted by the backend and
 * nothing here is computed client-side. Served on `GET /files/{uuid}` and inside
 * `GET /my-files/{uuid}/status`'s `file`.
 */
export interface ProcessingStep {
  step: 'transcription' | 'diarization' | 'voiceprints' | 'summary' | 'topics' | 'speaker_names';
  status: 'done' | 'off' | 'not_run' | 'not_recorded';
  recorded: 'full' | 'legacy' | 'none';
  provider: string | null;
  provider_display: string | null;
  model: string | null;
  where: 'server' | 'cloud' | null;
  timing: 'word' | 'segment' | 'none' | null;
  /** Transcription on the engine path only: why this model family ran. */
  routing?: AsrRoutingReason | null;
  /** Transcription on the engine path: `ctc-align:<repo>@<rev>` when forced alignment re-timed the words. */
  word_timing?: string | null;
  /** Transcription on the engine path: `vocabulary_not_applied`, `language_forced:<asked code>`. */
  asr_warnings?: string[] | null;
  /** Speaker detection on the engine path: how voiceprint windows were cut. */
  embed_window_rule?: string | null;
}

/** `RoutingReason` of `schemas/processing_provenance.py`. */
export type AsrRoutingReason =
  | 'user_choice'
  | 'auto_speed'
  | 'auto_task_translate'
  | 'auto_vocabulary'
  | 'auto_language_not_supported'
  | 'lid_unsupported_language'
  | 'lid_low_confidence'
  | 'lid_recheck'
  | 'parakeet_not_served'
  | 'translate_unsupported';

/**
 * What `GET /files/{uuid}` actually returns — `MediaFile` plus everything the
 * detail page needs and the gallery list does not.
 *
 * `MediaFile` stays the gallery/list shape on purpose (see this folder's
 * CLAUDE.md); this extends it rather than widening it, so a list component
 * can't silently start depending on a field the list endpoint never sends.
 */
export interface MediaFileDetail extends MediaFile {
  /**
   * For a live recording the caller owns: whether its audio is whole and whether the browser's
   * backup may replace it (`POST /api/live/sessions/{uuid}/recover`).
   */
  live_recording?: LiveRecordingState | null;
  /** For an imported transcript: the display name of the format it was read from. */
  import_format?: string | null;
  /**
   * Detail-only takedown fields (issue #576 §B.3) — kept off the list
   * schema, matching `is_quarantined`'s backend-side split.
   */
  quarantine_reason?: string | null;
  quarantined_at?: string | null;
  legal_hold?: boolean;

  /** The detected language and the transcribed track's tag disagree (#1263). */
  audio_language_mismatch?: boolean;
  /** The transcribed track's language tag as written (ISO 639-2), for the notice. */
  audio_track_language?: string | null;

  /**
   * Full tag objects, the same shape `/api/tags` returns (#326). `GET /files`
   * sends no tags, so this deliberately lives here and not on `MediaFile`.
   */
  tags?: Tag[];
  transcript_segments?: TranscriptSegment[];
  grouped_segments?: GroupedTranscriptSegment[];
  total_segments?: number;
  /** Cursor of the transcript page after the loaded segments; `null` once all are loaded. */
  next_segment_cursor?: string | null;
  speakers?: unknown[];
  collections?: unknown[];
  analytics?: { overall_analytics?: OverallAnalytics } | null;
  overall_analytics?: OverallAnalytics;

  // Summary / enrichment
  has_summary?: boolean;
  summary_opensearch_id?: string | null;
  summary_status?: string | null;

  // Model provenance (rendered by MetadataDisplay)
  asr_model?: string;
  asr_provider?: string;
  whisper_model?: string;
  diarization_model?: string;
  /**
   * Which engine actually diarized THIS file — `"ot-engine"` | `"pyannote"` | `null`.
   * There is no separate "fallback" value: an engine run that fell back to
   * PyAnnote is recorded as `"pyannote"`, since operationally both mean PyAnnote served
   * it. `null`/`undefined` means "not diarized / not recorded" — never render a default.
   */
  diarization_provider?: string | null;
  embedding_mode?: string;
  /** How each step was processed (#1229); rendered by `ProcessingProvenance`. */
  processing_steps?: ProcessingStep[];

  // Source / delivery
  source_url?: string;
  download_url?: string;

  // In-flight processing state
  progress?: number | null;
  /** Step text of the latest progress frame the server holds; seeds the step line on load. */
  progress_step?: string | null;
}

/**
 * Backend-shaped overlap-grouped transcript segment (snake_case), present on both
 * the file-detail payload and `GET /files/{uuid}/segments` as `grouped_segments`.
 * Mirrors the Pydantic `GroupedTranscriptSegment` schema. The backend owns grouping;
 * the frontend never recomputes it.
 *
 * Groups reference their segments by UUID — **never** embed copies. `transcript_segments`
 * is the single representation of segment data; a second copy inside groups meant every
 * optimistic update patched only one of them and the transcript rendered stale (#352).
 * `TranscriptDisplay.mapBackendGroup` is the one place that resolves these references.
 *
 * `start_segment_index` is global across pagination, and `overlap_group_id` is set on
 * single-member groups too so a run split across a page boundary can be stitched.
 */
export interface GroupedTranscriptSegment {
  is_overlap_group: boolean;
  overlap_group_id?: string | null;
  start_time: number;
  end_time: number;
  start_segment_index: number;
  segment_uuids: string[];
}

/**
 * One transcript segment as the segment list, the playhead lookup, the in-transcript search and
 * the speaker editors all see it. This is the single declaration: `transcriptStore`,
 * `scrollbarCalculations` and a speaker-typed `Segment` each used to carry their own, and the
 * copies drifted. The fields are the union; the optional ones are optional because older
 * payloads and search hits omit them.
 */
export interface TranscriptSegment {
  uuid: string; // Public UUID identifier (required)
  id?: number | string; // Legacy fallback (optional)
  start_time: number;
  end_time: number;
  text: string;
  speaker_id?: string; // UUID
  speaker_label?: string;
  resolved_speaker_name?: string;
  /**
   * The backend serialises the FULL speaker onto every segment, not just an
   * identity triple. This used to declare only `uuid`/`name`/`display_name`,
   * which is the type-level reason nothing stopped an unverified LLM guess
   * being rendered in the name slot (#741) — the suggestion fields were
   * invisible to the compiler, so reaching for a "better looking" field was
   * never flagged.
   *
   * ⚠️ `display_name` is the ONLY field meaning "a human confirmed this name":
   * `POST /speakers` and `PUT /speakers/{uuid}` both flip `verified` the moment
   * it is set. `suggested_name` + `confidence` + `suggestion_source` are the
   * machine guess and must be surfaced AS a suggestion, never as the name.
   * Note `resolved_speaker_name` above (and `Speaker.resolved_display_name`)
   * come from `canonical_speaker_label()`, which returns a typed `display_name`
   * or a VOICEPRINT-matched `suggested_name` (`suggestion_source` `voice_match` /
   * `profile_match`, confidence >= 0.75) — never an LLM one (`llm_analysis`).
   * They still mix "confirmed" and "matched by voice", so do not key
   * "has a human confirmed a name" off either of them.
   */
  speaker?: {
    uuid: string; // Public UUID identifier
    name: string;
    display_name?: string;
    suggested_name?: string;
    suggestion_source?: string;
    confidence?: number;
    verified?: boolean;
  };
  formatted_timestamp?: string;
  display_timestamp?: string;
  /** ASR confidence for the segment, when the provider reports one. */
  confidence?: number;
  /**
   * Redaction spans applied to `text`, present only when the redaction pipeline
   * has run. The frontend only ever checks whether the array is non-empty (to
   * decide whether to offer the show-original toggle), so the element shape is
   * deliberately left open — see `backend/app/services/redaction/`.
   */
  redactions?: unknown[];
  // Overlap fields for simultaneous speech display
  is_overlap?: boolean;
  overlap_group_id?: string;
  overlap_confidence?: number;
  overlap_index?: number; // Position within group (computed client-side)
  overlap_count?: number; // Total in group (computed client-side)
}

/**
 * Client-side camelCase view of {@link GroupedTranscriptSegment}.
 *
 * `TranscriptDisplay` maps the backend payload into this shape (and falls back to
 * computing it locally for older payloads that predate `grouped_segments`), then
 * passes it to `TranscriptSegmentList`. It lives here so the coordinator and the
 * child can't drift — it used to be declared privately in `TranscriptDisplay` while
 * the child typed the same prop `any[]`.
 *
 * `segments` stays open for the same reason `GroupedTranscriptSegment.segments` does.
 */
export interface GroupedSegmentView<S = TranscriptSegment> {
  isOverlapGroup: boolean;
  overlapGroupId?: string;
  startTime: number;
  endTime: number;
  segments: S[];
  /** Index of the first segment in the flat array — drives reading progress. */
  startSegmentIndex: number;
}

export interface DurationRange {
  min: number | null;
  max: number | null;
}

export interface DateRange {
  from: Date | null;
  to: Date | null;
}

/**
 * The slice of a file the transcript components read: its identity and the transcript
 * payload. Every field is optional because the components render before the detail
 * request lands and are mounted with partial files in tests. The index signature keeps it
 * assignable to the file-detail page's loose file object (`SegmentBearingFile`), which
 * carries many more fields that these components pass through untouched.
 */
export interface TranscriptSourceFile {
  uuid?: string;
  status?: string;
  user_id?: string;
  voiceprint_consent?: FileVoiceprintConsentState;
  /** `import`: a transcript with no media, so no voiceprints. */
  source_kind?: string | null;
  transcript_segments?: TranscriptSegment[];
  grouped_segments?: GroupedTranscriptSegment[];
  [key: string]: unknown;
}

/**
 * What the file-detail page holds in `file`. The fileDetail helpers pass the file through
 * structurally (each declares only the fields it reads, plus an index signature) and hand back
 * the same object they were given, so the page maps their narrow shapes back onto this type
 * with one assertion at each setter.
 */
export type FileDetailState = MediaFileDetail & Record<string, unknown>;
