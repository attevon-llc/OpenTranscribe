/**
 * Pure view rules for a connection card (plan sections 9.3, 9.5, 9.7): what its health line
 * says, and whether it needs attention. The server decides egress,
 * health and the tasks a connection serves; this only picks which of them to show first.
 */
import type { LLMErrorCode, UserLLMSettings } from '$lib/api/llmSettings';
import type { Translate } from '$lib/i18n';
import { TASK_KEYS } from '$lib/i18n/llmConnectionKeys';

export type HealthView =
  /** The newest real call failed. */
  | { kind: 'error'; code: LLMErrorCode | null; at: string | null }
  /** The newest real call worked. */
  | { kind: 'healthy'; at: string | null }
  /** Never used by a feature; the explicit test passed. */
  | { kind: 'testedOk'; at: string | null }
  /** Never used by a feature; the explicit test failed. */
  | { kind: 'testFailed'; at: string | null }
  /** Never used, never tested (or the settings changed since the test). */
  | { kind: 'notTested' };

/**
 * What a card says about a connection's health. Real traffic outranks the explicit test: a
 * connection that served a feature an hour ago is healthy whatever a test said last week, and
 * one whose newest call failed is in error whatever it once passed.
 */
export function healthView(config: UserLLMSettings): HealthView {
  const health = config.health;
  if (health?.state === 'error') {
    return {
      kind: 'error',
      code: health.last_error_code ?? null,
      at: health.last_error_at ?? null,
    };
  }
  if (health?.state === 'healthy') return { kind: 'healthy', at: health.last_used_at ?? null };
  if (config.test_status === 'success') return { kind: 'testedOk', at: config.last_tested ?? null };
  if (config.test_status === 'failed')
    return { kind: 'testFailed', at: config.last_tested ?? null };
  return { kind: 'notTested' };
}

/** Whether to flag the card: an error, a failed test, or a connection that was never tested. */
export function needsAttention(view: HealthView): boolean {
  return view.kind === 'error' || view.kind === 'testFailed' || view.kind === 'notTested';
}

/**
 * The delete confirmation's text (plan section 9.3): what is deleted and what its tasks fall
 * back to. A task assigned to the connection reverts to the default connection; if the deleted
 * connection IS the default, the server promotes another one when there is one.
 */
export function deleteMessage(
  config: UserLLMSettings,
  options: { isDefault: boolean; defaultName: string | null; locale: string },
  t: Translate
): string {
  const parts = [t('llm.connections.delete.message', { name: config.name })];
  if (config.tasks.length > 0) {
    const tasks = new Intl.ListFormat(options.locale, {
      style: 'long',
      type: 'conjunction',
    }).format(config.tasks.map((task) => t(TASK_KEYS[task].label)));
    parts.push(
      options.defaultName && !options.isDefault
        ? t('llm.connections.delete.fallback', { tasks, name: options.defaultName })
        : t('llm.connections.delete.fallbackNone', { tasks })
    );
  }
  if (options.isDefault) parts.push(t('llm.connections.delete.defaultNote'));
  return parts.join(' ');
}
