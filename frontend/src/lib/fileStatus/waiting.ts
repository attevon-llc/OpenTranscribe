/**
 * The sentence for a task waiting on an engine role (backend `services/engine_roles`).
 *
 * The API sends the role key, the reason code and the English sentence (`waiting_display`); the
 * interface language is chosen here from the two codes, and a code this build has no key for
 * falls back to the server's sentence.
 */
import type { Translate } from '$lib/i18n';

export interface WaitingFields {
  waiting_for?: string | null;
  waiting_reason?: string | null;
  waiting_display?: string | null;
}

/** `text.embed` -> `text_embed`: a role key is one i18n key segment. */
function roleKeyPart(code: string): string {
  return code.replace(/\./g, '_');
}

/** The translated name of an engine role, or `fallback` when this build has no key for it. */
export function engineRoleLabel(t: Translate, role: string, fallback: string): string {
  const key = `engineRoles.role.${roleKeyPart(role)}`;
  const label = t(key);
  return label === key ? fallback : label;
}

/** "Waiting for search embeddings: the engine has not loaded it yet", or null when not waiting. */
export function waitingText(t: Translate, task: WaitingFields): string | null {
  if (!task.waiting_for || !task.waiting_reason) return null;
  const fallback = task.waiting_display ?? null;
  const roleKey = `engineRoles.role.${roleKeyPart(task.waiting_for)}`;
  const reasonKey = `engineRoles.reason.${task.waiting_reason}`;
  const role = t(roleKey);
  const reason = t(reasonKey);
  if (role === roleKey || reason === reasonKey) return fallback;
  return t('engineRoles.waitingFor', { role, reason });
}
