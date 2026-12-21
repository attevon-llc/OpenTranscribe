/**
 * Explicit i18n key maps for values that come from a closed set or from the
 * backend's wire vocabulary (#970).
 *
 * Building a key by interpolating such a value into a template literal renders the
 * raw dotted key the moment the value has no string — and nothing fails: `check:i18n`
 * checks locale parity, not that a requested key exists. Every key here is a literal,
 * so `keyMaps.test.ts` can prove it resolves in every locale, and `Record<Union, …>`
 * makes the compiler reject a union member added without an entry.
 */
import type { Translate } from '$lib/i18n';
import type { ChatErrorCode, SearchMode } from '$lib/types/chat';
import type { LlmFeatureEventType } from '$lib/api/llmUsage';
import type { DerivedSource } from '$lib/types/media';
import type { ContextWindowStatus, ReasoningOffSwitch } from '$lib/api/llmSettings';
import type { GrantableRole } from '$lib/api/groupMappings';
import type { AccessLevel, GrantStatus } from '$lib/api/supportAccess';
import type { StoredNoticeType } from '$lib/api/takedownNotices';
import type { WATCH_FILE_STATUSES } from '$lib/api/watchSourcesApi';
import type { RecordingSettings } from '$lib/api/userSettings';
import type { UploadType } from '$lib/services/upload/types';
import type { ReviewAction, ReviewNote, ReviewReason } from '$lib/api/voiceprintUpgrade';
import type {
  JobState,
  JobTaskKey,
  TaskState,
  TierKey,
  TranscriptionStageKey,
} from '$lib/notifications/processingJob';

type KeyMap = Readonly<Record<string, string>>;

const has = (map: object, value: string) => Object.prototype.hasOwnProperty.call(map, value);

/** The mapped key for `value`, or `fallbackKey` when the value is unknown/absent. */
export function keyFor(map: KeyMap, value: string | null | undefined, fallbackKey: string): string {
  return (typeof value === 'string' && has(map, value) ? map[value] : undefined) ?? fallbackKey;
}

/**
 * Translated label for `value`, or the raw value itself when the backend sent
 * something this build has no string for — an identifier beats a dotted key.
 */
export function labelFor(
  t: Translate,
  map: KeyMap,
  value: string | null | undefined,
  options?: Record<string, unknown>
): string {
  const key = typeof value === 'string' && has(map, value) ? map[value] : undefined;
  if (key !== undefined) return t(key, options);
  return value ?? '';
}

export const SEARCH_MODE_KEYS: Record<SearchMode, string> = {
  hybrid: 'chat.searchMode.hybrid',
  semantic: 'chat.searchMode.semantic',
  keyword: 'chat.searchMode.keyword',
};

export type ChatGroupKey = 'today' | 'yesterday' | 'last7Days' | 'last30Days' | 'older';
export const CHAT_GROUP_KEYS: Record<ChatGroupKey, string> = {
  today: 'chat.groups.today',
  yesterday: 'chat.groups.yesterday',
  last7Days: 'chat.groups.last7Days',
  last30Days: 'chat.groups.last30Days',
  older: 'chat.groups.older',
};

/** `state.error` in the chat store: a stream code, a store literal, or arbitrary text. */
export const CHAT_STATE_ERROR_KEYS: Record<
  ChatErrorCode | 'send' | 'conversationNotFound' | 'loadConversations' | 'loadMessages',
  string
> = {
  llm_unconfigured: 'chat.errors.llm_unconfigured',
  llm_config_unusable: 'chat.errors.llm_config_unusable',
  quota_exceeded: 'chat.errors.quota_exceeded',
  rate_limited: 'chat.errors.rate_limited',
  provider_error: 'chat.errors.provider_error',
  provider_unavailable: 'chat.errors.provider_unavailable',
  timeout: 'chat.errors.timeout',
  cancelled: 'chat.errors.cancelled',
  connection_interrupted: 'chat.errors.connection_interrupted',
  export_failed: 'chat.errors.export_failed',
  transcript_not_ready: 'chat.errors.transcript_not_ready',
  llm_budget_exceeded: 'chat.errors.llm_budget_exceeded',
  llm_budget_unavailable: 'chat.errors.llm_budget_unavailable',
  chat_scope_unavailable: 'chat.errors.chat_scope_unavailable',
  send: 'chat.errors.send',
  conversationNotFound: 'chat.errors.conversationNotFound',
  loadConversations: 'chat.errors.loadConversations',
  loadMessages: 'chat.errors.loadMessages',
};
export const CHAT_STATE_ERROR_FALLBACK = 'chat.message.errorGeneric';

/** The AI feature behind a usage record (`GET /usage/me` `by_feature`). */
export const LLM_FEATURE_KEYS: Record<LlmFeatureEventType, string> = {
  'chat.tokens': 'settings.llmUsage.feature.chat',
  'summary.tokens': 'settings.llmUsage.feature.summary',
  'topics.tokens': 'settings.llmUsage.feature.topics',
  'speaker_id.tokens': 'settings.llmUsage.feature.speakerId',
  'redaction.tokens': 'settings.llmUsage.feature.redaction',
};

export const PROVENANCE_SOURCE_KEYS: Record<DerivedSource | 'unresolved', string> = {
  container: 'provenance.source.container',
  filename: 'provenance.source.filename',
  transcript: 'provenance.source.transcript',
  llm: 'provenance.source.llm',
  manual: 'provenance.source.manual',
  none: 'provenance.source.none',
  unresolved: 'provenance.source.unresolved',
};

export const GROUP_MAPPING_ROLE_KEYS: Record<GrantableRole, string> = {
  user: 'settings.groupMappings.role.user',
  admin: 'settings.groupMappings.role.admin',
};

export const REASONING_OFF_SWITCH_KEYS: Record<ReasoningOffSwitch, string> = {
  unknown: 'settings.llmProvider.reasoningOffSwitch.unknown',
  unsupported: 'settings.llmProvider.reasoningOffSwitch.unsupported',
  no_reasoning: 'settings.llmProvider.reasoningOffSwitch.no_reasoning',
  absent: 'settings.llmProvider.reasoningOffSwitch.absent',
  works: 'settings.llmProvider.reasoningOffSwitch.works',
};

/** `measured` has no string of its own: its text depends on the relation (below). */
export const CONTEXT_WINDOW_STATUS_KEYS: Record<
  Exclude<ContextWindowStatus, 'measured'>,
  string
> = {
  unknown: 'settings.llmProvider.contextWindow.unknown',
  unsupported: 'settings.llmProvider.contextWindow.unsupported',
  not_found: 'settings.llmProvider.contextWindow.not_found',
  unreachable: 'settings.llmProvider.contextWindow.unreachable',
};

export const CONTEXT_WINDOW_RELATION_KEYS: Record<'below' | 'above' | 'match', string> = {
  below: 'settings.llmProvider.contextWindow.measured_below',
  above: 'settings.llmProvider.contextWindow.measured_above',
  match: 'settings.llmProvider.contextWindow.measured_match',
};

/** One key per queue of the backend's `CeleryQueues.ALL` (pinned by keyMaps.test.ts). */
export const QUEUE_NAME_KEYS: Record<string, string> = {
  gpu: 'settings.statistics.queueGpu',
  download: 'settings.statistics.queueDownload',
  nlp: 'settings.statistics.queueNlp',
  embedding: 'settings.statistics.queueEmbedding',
  cpu: 'settings.statistics.queueCpu',
  utility: 'settings.statistics.queueUtility',
  'cloud-asr': 'settings.statistics.queueCloudAsr',
  redaction: 'settings.statistics.queueRedaction',
  engine: 'settings.statistics.queueEngine',
  'voiceprint-upgrade': 'settings.statistics.queueVoiceprintUpgrade',
  celery: 'settings.statistics.queueDefault',
};

export const REDACTION_STYLE_KEYS: Record<string, string> = {
  label: 'settings.contentRedaction.styleOption.label',
  asterisks: 'settings.contentRedaction.styleOption.asterisks',
  first_letter: 'settings.contentRedaction.styleOption.first_letter',
  blur: 'settings.contentRedaction.styleOption.blur',
};

export const REDACTION_DETECTOR_KEYS: Record<string, string> = {
  profanity: 'settings.contentRedaction.detector.profanity',
  pii: 'settings.contentRedaction.detector.pii',
  toxicity: 'settings.contentRedaction.detector.toxicity',
  llm: 'settings.contentRedaction.detector.llm',
};

export const REDACTION_CATEGORY_KEYS: Record<string, string> = {
  profanity: 'settings.contentRedaction.category.profanity',
  pii: 'settings.contentRedaction.category.pii',
  toxicity: 'settings.contentRedaction.category.toxicity',
  custom: 'settings.contentRedaction.category.custom',
};

export const WATCH_FILE_STATUS_KEYS: Record<(typeof WATCH_FILE_STATUSES)[number], string> = {
  pending: 'settings.watchSources.files.status.pending',
  downloading: 'settings.watchSources.files.status.downloading',
  importing: 'settings.watchSources.files.status.importing',
  imported: 'settings.watchSources.files.status.imported',
  skipped_duplicate: 'settings.watchSources.files.status.skipped_duplicate',
  skipped_old: 'settings.watchSources.files.status.skipped_old',
  skipped_invalid: 'settings.watchSources.files.status.skipped_invalid',
  processing: 'settings.watchSources.files.status.processing',
  error: 'settings.watchSources.files.status.error',
  stitched_part: 'settings.watchSources.files.status.stitched_part',
  waiting_for_parts: 'settings.watchSources.files.status.waiting_for_parts',
};

/** Consolidated processing card: task chips, task states and transcription steps. */
export const JOB_TASK_KEYS: Record<JobTaskKey, string> = {
  import: 'notifications.job.task.import',
  transcription: 'notifications.job.task.transcription',
  diarization: 'notifications.job.task.diarization',
  redaction: 'notifications.job.task.redaction',
  search_indexing: 'notifications.job.task.search_indexing',
  file_facts: 'notifications.job.task.file_facts',
  analytics: 'notifications.job.task.analytics',
  speaker_attributes: 'notifications.job.task.speaker_attributes',
  speaker_identification: 'notifications.job.task.speaker_identification',
  speaker_clustering: 'notifications.job.task.speaker_clustering',
  summary: 'notifications.job.task.summary',
  summary_indexing: 'notifications.job.task.summary_indexing',
  topics: 'notifications.job.task.topics',
  auto_label: 'notifications.job.task.auto_label',
};

export const JOB_TIER_KEYS: Record<TierKey, string> = {
  main: 'notifications.job.tier.main',
  finishing: 'notifications.job.tier.finishing',
  ai: 'notifications.job.tier.ai',
};

export const JOB_TASK_STATE_KEYS: Record<TaskState, string> = {
  pending: 'notifications.job.state.pending',
  running: 'notifications.job.state.running',
  done: 'notifications.job.state.done',
  failed: 'notifications.job.state.failed',
  skipped: 'notifications.job.state.skipped',
};

export const JOB_STEP_KEYS: Record<TranscriptionStageKey, string> = {
  prepare: 'notifications.job.step.prepare',
  transcribe: 'notifications.job.step.transcribe',
  diarize: 'notifications.job.step.diarize',
  finalize: 'notifications.job.step.finalize',
  speakers: 'notifications.job.step.speakers',
};

export const JOB_STATE_KEYS: Record<JobState, string> = {
  processing: 'notifications.job.stateRunning',
  finishing: 'notifications.job.stateFinishing',
  complete: 'notifications.job.stateComplete',
  attention: 'notifications.job.stateAttention',
  ready: 'notifications.job.stateReady',
};

/** Notification "Keep notifications for" choices, keyed by RetentionSetting (#1217). */
export const NOTIFICATION_RETENTION_KEYS: Record<string, string> = {
  read24h: 'notifications.retention.read24h',
  read7d: 'notifications.retention.read7d',
  never: 'notifications.retention.never',
};

export const DURATION_CHIP_KEYS: Record<string, string> = {
  duration1to10: 'filter.duration1to10',
  duration11to30: 'filter.duration11to30',
  duration31to60: 'filter.duration31to60',
  duration60plus: 'filter.duration60plus',
};

export const SHARE_PERMISSION_KEYS: Record<string, string> = {
  viewer: 'sharing.permissionViewer',
  editor: 'sharing.permissionEditor',
  owner: 'sharing.permissionOwner',
};

export const ASR_TEST_STATUS_KEYS = {
  connected: 'settings.asrProvider.status.connected',
  failed: 'settings.asrProvider.status.failed',
} as const;

/** Support-access grant status (issue #1122): server-computed, one key per member. */
export const SUPPORT_STATUS_KEYS: Record<GrantStatus, string> = {
  pending: 'supportAccess.status.pending',
  active: 'supportAccess.status.active',
  denied: 'supportAccess.status.denied',
  expired: 'supportAccess.status.expired',
  revoked: 'supportAccess.status.revoked',
  lapsed: 'supportAccess.status.lapsed',
};

export const SUPPORT_LEVEL_KEYS: Record<AccessLevel, string> = {
  read: 'supportAccess.level.read',
  write: 'supportAccess.level.write',
};

/** One whole sentence per level, so no translation has to inflect a level name into a template. */
export const BREAK_GLASS_SUMMARY_KEYS: Record<AccessLevel, string> = {
  read: 'supportAccess.breakGlass.confirmSummaryRead',
  write: 'supportAccess.breakGlass.confirmSummaryWrite',
};

/** Why a support session ended (every reason except a silent logout). */
export const SUPPORT_SESSION_END_KEYS = {
  user: 'supportAccess.session.user',
  expired: 'supportAccess.session.expired',
  revoked: 'supportAccess.session.revoked',
  invalid: 'supportAccess.session.invalid',
} as const;

/** What kind of notice a takedown record documents (issue #1254). */
export const TAKEDOWN_NOTICE_TYPE_KEYS: Record<StoredNoticeType, string> = {
  dmca: 'takedown.type.dmca',
  court_order: 'takedown.type.court_order',
  abuse_report: 'takedown.type.abuse_report',
  aup: 'takedown.type.aup',
  other: 'takedown.type.other',
  operator_action: 'takedown.type.operator_action',
};

/** A takedown link's status, plus the derived `resolved` of a whole notice (issue #1254). */
export const TAKEDOWN_STATUS_KEYS = {
  open: 'takedown.status.open',
  counter_notice: 'takedown.status.counter_notice',
  upheld: 'takedown.status.upheld',
  released: 'takedown.status.released',
  removed: 'takedown.status.removed',
  resolved: 'takedown.status.resolved',
} as const;

/** What a legal hold on a file or collection says to the person it stopped (issue #1276). */
export const HOLD_REFUSAL_KEYS: Record<string, string> = {
  organization: 'holds.refusal.organization',
  platform: 'holds.refusal.platform',
  'organization,platform': 'holds.refusal.both',
};

/** What a rejected search operator value says, by the stable `detail.code` of the 400 (#1076). */
export const SEARCH_SYNTAX_ERROR_KEYS: Record<string, string> = {
  'search.syntax.invalid_date': 'search.syntax.invalid_date',
  'search.syntax.invalid_type': 'search.syntax.invalid_type',
  'search.syntax.invalid_language': 'search.syntax.invalid_language',
  'search.syntax.too_many_values': 'search.syntax.too_many_values',
  'search.syntax.single_value': 'search.syntax.single_value',
};

/** What a refused synonyms save says, by the stable `detail.code` of the 409/422/503 (#1076 SQ-L). */
export const SEARCH_SYNONYMS_ERROR_KEYS: Record<string, string> = {
  'search.synonyms.too_many_rules': 'settings.search.synonymsError.tooManyRules',
  'search.synonyms.rule_empty': 'settings.search.synonymsError.ruleEmpty',
  'search.synonyms.rule_too_long': 'settings.search.synonymsError.ruleTooLong',
  'search.synonyms.rule_characters': 'settings.search.synonymsError.ruleCharacters',
  'search.synonyms.rule_needs_terms': 'settings.search.synonymsError.ruleNeedsTerms',
  'search.synonyms.rule_arrow': 'settings.search.synonymsError.ruleArrow',
  'search.synonyms.rule_too_many_terms': 'settings.search.synonymsError.ruleTooManyTerms',
  'search.synonyms.rule_duplicate': 'settings.search.synonymsError.ruleDuplicate',
  'search.synonyms.unsupported': 'settings.search.synonymsError.unsupported',
  'search.synonyms.needs_rebuild': 'settings.search.synonymsError.needsRebuild',
  'search.synonyms.file_unavailable': 'settings.search.synonymsError.fileUnavailable',
  'search.synonyms.refresh_failed': 'settings.search.synonymsError.refreshFailed',
};

/** The hover text of the "Legal hold" badge, by who holds the item (issue #1276). */
export const HOLD_BADGE_TITLE_KEYS: Record<string, string> = {
  organization: 'holds.badgeTitle.organization',
  platform: 'holds.badgeTitle.platform',
  'organization,platform': 'holds.badgeTitle.both',
};

/** Who placed the hold, on the held-file banner (legal-hold design notes). Never why. */
export const HOLD_BANNER_KEYS: Record<string, string> = {
  organization: 'holds.banner.byOrganization',
  platform: 'holds.banner.byPlatform',
  'organization,platform': 'holds.banner.byBoth',
};

/** The key a `held_by` list selects in :data:`HOLD_REFUSAL_KEYS` / :data:`HOLD_BADGE_TITLE_KEYS`. */
export const holdAuthorityKey = (heldBy: readonly string[] | null | undefined): string =>
  [...(heldBy ?? [])].sort().join(',');

/** What a refusal by the legal processing gate says, by its stable ``detail.code``. */
export const LEGAL_REFUSAL_KEYS: Record<string, string> = {
  legal_acceptance_required: 'legal.errors.acceptanceRequired',
  legal_document_unavailable: 'legal.errors.documentUnavailable',
  legal_gate_unavailable: 'legal.errors.gateUnavailable',
};

/**
 * Stable `detail.code` values of API refusals the client says in the reader's language.
 * `getErrorMessage` reads this for every call site; the server's English `message` is kept
 * for any code not listed here.
 */
export const API_ERROR_CODE_KEYS: Record<string, string> = {
  ...LEGAL_REFUSAL_KEYS,
  invitation_invalid: 'auth.acceptInvite.invalidLink',
  verification_link_invalid: 'auth.verifyEmail.failed',
  // POST /files/{uuid}/summarize while a summary is already queued or running (#562).
  summary_in_progress: 'summary.alreadyInProgress',
  // PUT /llm-settings/config/{uuid} and POST /llm-settings/set-active (connection Disable/Enable).
  llm_connection_disabled: 'llm.connections.error.disabled',
  llm_default_connection_cannot_be_disabled: 'llm.connections.error.defaultCannotBeDisabled',
  // Reprocess, retry, recover or an upload onto a file under takedown (409, `detail.error`).
  file_under_takedown: 'files.takedownRefused',
};

/** `recording_quality` user setting: the stored code, shown with its sample rate and bitrate. */
export const RECORDING_QUALITY_KEYS: Record<RecordingSettings['recording_quality'], string> = {
  standard: 'settings.recording.qualityStandard',
  high: 'settings.recording.qualityHigh',
  maximum: 'settings.recording.qualityMaximum',
};

/** The upload tray's source badge. */
export const UPLOAD_TYPE_KEYS: Record<UploadType, string> = {
  file: 'upload.typeBadge.file',
  url: 'upload.typeBadge.url',
  recording: 'upload.typeBadge.recording',
  'extracted-audio': 'upload.typeBadge.extractedAudio',
};

/** The search box's suggestion badge; other suggestion types show their own value. */
export const SEARCH_SUGGESTION_TYPE_KEYS: Record<string, string> = {
  recent: 'search.suggestion.recent',
  hint: 'search.suggestion.hint',
};

/** Why the voiceprint upgrade asks about a speaker (`ReviewReason` in the generated contract). */
export const SPEAKER_REVIEW_REASON_KEYS: Record<ReviewReason, string> = {
  rematch_disagrees: 'speakers.review.reason.rematch_disagrees',
  low_confidence: 'speakers.review.reason.low_confidence',
  outlier: 'speakers.review.reason.outlier',
  low_quality: 'speakers.review.reason.low_quality',
  media_missing: 'speakers.review.reason.media_missing',
};

/** The answers a review offers (`ReviewAction`). */
export const SPEAKER_REVIEW_ACTION_KEYS: Record<ReviewAction, string> = {
  keep: 'speakers.review.action.keep',
  accept: 'speakers.review.action.accept',
  unlink: 'speakers.review.action.unlink',
  reembed: 'speakers.review.action.reembed',
};

/** Why a review shows the actions it shows (`ReviewNote`). */
export const SPEAKER_REVIEW_NOTE_KEYS: Record<ReviewNote, string> = {
  proposal: 'speakers.review.note.proposal',
  single_window: 'speakers.review.note.single_window',
  voiceprints_off: 'speakers.review.note.voiceprints_off',
};

/** The upgrade run's state (`VoiceprintUpgradeStatus.state`). */
export const VOICEPRINT_UPGRADE_STATE_KEYS: Record<string, string> = {
  none: 'voiceprintUpgrade.state.none',
  running: 'voiceprintUpgrade.state.running',
  paused: 'voiceprintUpgrade.state.paused',
  stopped: 'voiceprintUpgrade.state.stopped',
  verifying: 'voiceprintUpgrade.state.verifying',
  complete: 'voiceprintUpgrade.state.complete',
  failed: 'voiceprintUpgrade.state.failed',
};

/** The run's counters by item status; `total` is shown as the denominator. */
export const VOICEPRINT_UPGRADE_COUNT_KEYS: Record<string, string> = {
  done: 'voiceprintUpgrade.counts.done',
  skipped_media_missing: 'voiceprintUpgrade.counts.skipped_media_missing',
  skipped_privacy: 'voiceprintUpgrade.counts.skipped_privacy',
  failed: 'voiceprintUpgrade.counts.failed',
  review: 'voiceprintUpgrade.counts.review',
};

/** The item phases (1 = linked to a person, 2 = machine-made links, 3 = the rest). */
export const VOICEPRINT_UPGRADE_PHASE_KEYS: Record<string, string> = {
  '1': 'voiceprintUpgrade.phase.1',
  '2': 'voiceprintUpgrade.phase.2',
  '3': 'voiceprintUpgrade.phase.3',
};

/** Why a run waits for a person (`pause_reason`); an empty reason means an admin paused it. */
export const VOICEPRINT_UPGRADE_PAUSE_REASON_KEYS: Record<string, string> = {
  engine_model_changed: 'voiceprintUpgrade.pauseReason.engine_model_changed',
  model_unpinned: 'voiceprintUpgrade.pauseReason.model_unpinned',
  verify_mismatch: 'voiceprintUpgrade.pauseReason.verify_mismatch',
  held_voiceprints_unmigrated: 'voiceprintUpgrade.pauseReason.held_voiceprints_unmigrated',
};
