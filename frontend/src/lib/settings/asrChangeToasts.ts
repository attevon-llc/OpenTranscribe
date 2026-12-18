/**
 * How the Transcription tabs report a change to saved ASR providers: what it did to the
 * pipeline (fixed translated sentences from `asrOutcome`, never server text) and, on a
 * refusal, the reason by code (`pipelineFailureKey`) or the caller's generic message.
 * Shared by the Model tab's "Transcribe with" select and the Cloud providers list.
 */
import { toastStore } from '$stores/app/toast';
import type { ChangeMessage } from '$lib/settings/asrOutcome';
import { pipelineFailureKey } from '$lib/settings/pipelineIssues';
import { getErrorMessage } from '$lib/utils/apiError';

type Translate = (key: string, vars?: Record<string, unknown>) => string;

export function announceChanges(messages: ChangeMessage[], translate: Translate): void {
  for (const m of messages) {
    const text = m.key ? translate(m.key) : m.fallbackText ?? '';
    if (m.severity === 'error') toastStore.error(text, 8000);
    else if (m.severity === 'warning') toastStore.warning(text, 8000);
    else toastStore.info(text, 8000);
  }
}

export function failureText(err: unknown, fallbackKey: string, translate: Translate): string {
  const key = pipelineFailureKey(err, fallbackKey);
  return key ? translate(key) : getErrorMessage(err, translate(fallbackKey));
}
