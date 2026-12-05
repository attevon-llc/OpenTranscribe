/**
 * View rules of the embedding-space screens (#978 phase 2). The server decides every outcome
 * (which move is allowed, what a refusal says); this only picks the copy. Every i18n key here is
 * a literal, never built from a variable (`keyMaps.test.ts` explains why).
 */
import type { MoveRefusalReason, SpaceRun } from '$lib/api/searchSpaces';
import { refusalReason } from '$lib/api/searchSpaces';
import { getErrorMessage } from '$lib/utils/apiError';

const REFUSAL_KEYS: Record<MoveRefusalReason, string> = {
  unknown_model: 'settings.searchSpaces.refusal.unknown_model',
  not_allowed: 'settings.searchSpaces.refusal.not_allowed',
  not_served: 'settings.searchSpaces.refusal.not_served',
  too_many_spaces: 'settings.searchSpaces.refusal.too_many_spaces',
  provider_not_remote: 'settings.searchSpaces.refusal.provider_not_remote',
  same_space: 'settings.searchSpaces.refusal.same_space',
  move_open: 'settings.searchSpaces.refusal.move_open',
  run_in_progress: 'settings.searchSpaces.refusal.run_in_progress',
  disk_short: 'settings.searchSpaces.refusal.disk_short',
  no_tenant_space: 'settings.searchSpaces.refusal.no_tenant_space',
  not_in_window: 'settings.searchSpaces.refusal.not_in_window',
  source_unavailable: 'settings.searchSpaces.refusal.source_unavailable',
  tenant_changed: 'settings.searchSpaces.refusal.tenant_changed',
  not_cancellable: 'settings.searchSpaces.refusal.not_cancellable',
  not_a_move: 'settings.searchSpaces.refusal.not_a_move',
};

const RUN_STATE_KEYS: Record<string, string> = {
  building: 'settings.searchSpaces.runState.building',
  swapping: 'settings.searchSpaces.runState.swapping',
  swapped: 'settings.searchSpaces.runState.swapped',
  rolling_back: 'settings.searchSpaces.runState.rolling_back',
  failed: 'settings.searchSpaces.runState.failed',
  cancelled: 'settings.searchSpaces.runState.cancelled',
  rolled_back: 'settings.searchSpaces.runState.rolled_back',
  retired: 'settings.searchSpaces.runState.retired',
};

const SPACE_STATE_KEYS: Record<string, string> = {
  building: 'settings.searchSpaces.spaceState.building',
  live: 'settings.searchSpaces.spaceState.live',
  retiring: 'settings.searchSpaces.spaceState.retiring',
  retired: 'settings.searchSpaces.spaceState.retired',
};

const HEALTH_KEYS: Record<string, string> = {
  ok: 'settings.searchSpaces.health.ok',
  not_served: 'settings.searchSpaces.health.not_served',
  no_identity: 'settings.searchSpaces.health.no_identity',
};

const KIND_KEYS: Record<SpaceRun['kind'], string> = {
  rebuild: 'settings.searchSpaces.kind.rebuild',
  copy: 'settings.searchSpaces.kind.copy',
  tenant_move: 'settings.searchSpaces.kind.tenant_move',
};

type Translate = (key: string, options?: Record<string, unknown>) => string;

const lookup = (map: Record<string, string>, code: string, t: Translate, fallback: string) =>
  Object.hasOwn(map, code) ? t(map[code] as string) : fallback;

export const runStateLabel = (t: Translate, state: string) =>
  lookup(RUN_STATE_KEYS, state, t, state);
export const spaceStateLabel = (t: Translate, state: string) =>
  lookup(SPACE_STATE_KEYS, state, t, state);
export const healthLabel = (t: Translate, health: string) => lookup(HEALTH_KEYS, health, t, health);
export const runKindLabel = (t: Translate, kind: SpaceRun['kind']) => t(KIND_KEYS[kind]);

/** A run still working or still inside its retention window: the tenant has an open move. */
export const isOpenRun = (run: SpaceRun) =>
  ['building', 'swapping', 'swapped', 'rolling_back'].includes(run.state);

/** The sentence for a failed request: a typed refusal in the person's language, else the server's. */
export function moveErrorMessage(error: unknown, t: Translate, fallback: string): string {
  const reason = refusalReason(error);
  return reason && Object.hasOwn(REFUSAL_KEYS, reason)
    ? t(REFUSAL_KEYS[reason])
    : getErrorMessage(error, fallback);
}
