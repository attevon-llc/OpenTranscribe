/**
 * Which words go with a failed session: the i18n key of the title (and of the hint, when
 * there is one) for each `LiveFailure`. Presentation only; what failed is decided by the
 * store and the controller.
 */
import type { LiveFailure } from '$stores/liveSession';

export interface FailureCopy {
  titleKey: string;
  hintKey: string | null;
  /** The page offers the browser's recording (upload or download) for this failure. */
  offersBackup: boolean;
}

const KEYS: Record<LiveFailure['kind'], Omit<FailureCopy, 'offersBackup'>> = {
  microphone_denied: {
    titleKey: 'live.error.microphoneDenied',
    hintKey: 'live.error.microphoneDeniedHint',
  },
  no_microphone: { titleKey: 'live.error.noMicrophone', hintKey: null },
  refused: { titleKey: 'live.error.refused', hintKey: null },
  session_cap: { titleKey: 'live.error.sessionCap', hintKey: null },
  engine_not_offered: { titleKey: 'live.error.engineNotOffered', hintKey: null },
  no_slot: { titleKey: 'live.busy.title', hintKey: null },
  busy: { titleKey: 'live.busy.title', hintKey: null },
  engine_error: { titleKey: 'live.error.engine', hintKey: null },
  socket_lost: { titleKey: 'live.recover.title', hintKey: null },
  token_invalid: { titleKey: 'live.error.tokenInvalid', hintKey: null },
  revoked: { titleKey: 'live.error.revoked', hintKey: null },
  origin_not_allowed: { titleKey: 'live.error.origin', hintKey: null },
  client_lost: { titleKey: 'live.recover.title', hintKey: null },
  protocol: { titleKey: 'live.error.protocol', hintKey: null },
  unknown: { titleKey: 'live.error.unknown', hintKey: null },
};

/** Failures after which the audio already captured is worth keeping. */
const KEEPS_BACKUP: ReadonlySet<LiveFailure['kind']> = new Set([
  'socket_lost',
  'client_lost',
  'engine_error',
  'protocol',
  'revoked',
  'token_invalid',
]);

export function failureCopy(failure: LiveFailure): FailureCopy {
  return { ...KEYS[failure.kind], offersBackup: KEEPS_BACKUP.has(failure.kind) };
}

/** Seconds to count down from before offering "try again", for a busy or no-slot failure. */
export function retryAfterSeconds(failure: LiveFailure): number | null {
  if (failure.kind === 'no_slot') return failure.retryAfterS;
  if (failure.kind === 'busy' && failure.retryAfterMs > 0)
    return Math.ceil(failure.retryAfterMs / 1000);
  return null;
}
