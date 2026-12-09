import { PrivacyApi, isTerminalPurgeState, type PurgeStatus } from '$lib/api/privacy';

/** Milliseconds between reads of a purge task. */
export const PURGE_POLL_MS = 2000;
/** The purge keeps running server-side after this; only the following stops. */
export const PURGE_FOLLOW_MAX_MS = 5 * 60 * 1000;

/**
 * Follow a purge task until it ends, reporting each read. Returns a stop function (call it when
 * the screen goes away). A failed read is retried, never reported as a state; a reply without a
 * state is treated as a failed read. `onGiveUp` fires when the time budget ends first.
 */
export function followPurge(
  taskId: string,
  onStatus: (status: PurgeStatus) => void,
  options: { pollMs?: number; maxMs?: number; onGiveUp?: () => void } = {}
): () => void {
  const pollMs = options.pollMs ?? PURGE_POLL_MS;
  const deadline = Date.now() + (options.maxMs ?? PURGE_FOLLOW_MAX_MS);
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | null = null;

  const tick = async () => {
    if (stopped) return;
    try {
      const next = await PrivacyApi.getPurgeStatus(taskId);
      if (stopped) return;
      if (!next || typeof next.status !== 'string') throw new Error('malformed purge status');
      onStatus(next);
      if (isTerminalPurgeState(next.status)) return;
    } catch (error) {
      console.error('Reading the purge status failed:', error);
    }
    if (Date.now() >= deadline) {
      options.onGiveUp?.();
      return;
    }
    timer = setTimeout(() => void tick(), pollMs);
  };
  void tick();

  return () => {
    stopped = true;
    if (timer) clearTimeout(timer);
  };
}
