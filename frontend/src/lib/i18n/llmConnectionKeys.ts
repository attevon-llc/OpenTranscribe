/**
 * Literal i18n keys for the closed sets the LLM connection UI shows (generated wire enums).
 *
 * `Record<Union, ...>` makes the compiler reject a server enum member added without an entry,
 * and every key is a literal so `check:i18n` and `llmConnectionKeys.test.ts` can prove it exists
 * in every locale. Kept out of `keyMaps.ts`, which sits in the root layout's static closure.
 */
import type { LLMErrorCode, LLMTask, LLMTestReason } from '$lib/api/llmSettings';

/** One sentence per failed-test class: what happened and what to do about it. */
export const TEST_REASON_KEYS: Record<LLMTestReason, string> = {
  auth_failed: 'llm.connections.reason.auth_failed',
  key_required: 'llm.connections.reason.key_required',
  stored_key_unreadable: 'llm.connections.reason.stored_key_unreadable',
  model_not_found: 'llm.connections.reason.model_not_found',
  endpoint_not_found: 'llm.connections.reason.endpoint_not_found',
  unreachable: 'llm.connections.reason.unreachable',
  timeout: 'llm.connections.reason.timeout',
  rate_limited: 'llm.connections.reason.rate_limited',
  quota_exceeded: 'llm.connections.reason.quota_exceeded',
  endpoint_blocked: 'llm.connections.reason.endpoint_blocked',
  adc_unavailable: 'llm.connections.reason.adc_unavailable',
  credentials_unavailable: 'llm.connections.reason.credentials_unavailable',
  config_invalid: 'llm.connections.reason.config_invalid',
  empty_response: 'llm.connections.reason.empty_response',
  provider_error: 'llm.connections.reason.provider_error',
  unknown: 'llm.connections.reason.unknown',
};

/** The class of failure a connection's last real call ended in (its runtime health). */
export const HEALTH_ERROR_KEYS: Record<LLMErrorCode, string> = {
  auth_failed: 'llm.connections.healthError.auth_failed',
  rate_limited: 'llm.connections.healthError.rate_limited',
  model_not_found: 'llm.connections.healthError.model_not_found',
  quota_exceeded: 'llm.connections.healthError.quota_exceeded',
  timeout: 'llm.connections.healthError.timeout',
  provider_error: 'llm.connections.healthError.provider_error',
  budget_refused: 'llm.connections.healthError.budget_refused',
  egress_refused: 'llm.connections.healthError.egress_refused',
};

export interface TaskKeys {
  label: string;
  description: string;
}

/** Each task a connection can serve: a short name (chips, rows) and a one-line explanation. */
export const TASK_KEYS: Record<LLMTask, TaskKeys> = {
  summary: {
    label: 'llm.connections.task.summary.label',
    description: 'llm.connections.task.summary.description',
  },
  chat: {
    label: 'llm.connections.task.chat.label',
    description: 'llm.connections.task.chat.description',
  },
  speaker_suggestions: {
    label: 'llm.connections.task.speaker_suggestions.label',
    description: 'llm.connections.task.speaker_suggestions.description',
  },
  topics: {
    label: 'llm.connections.task.topics.label',
    description: 'llm.connections.task.topics.description',
  },
  redaction_detection: {
    label: 'llm.connections.task.redaction_detection.label',
    description: 'llm.connections.task.redaction_detection.description',
  },
};
