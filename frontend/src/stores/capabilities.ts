/**
 * Edition capabilities / entitlements store.
 *
 * Mirrors GET /api/system/capabilities — the backend decides which feature
 * surfaces exist for this deployment (community: everything; cloud: the
 * managed subset, tier-aware). The UI renders only enabled surfaces; the
 * backend independently 404s disabled endpoints, so this is purely cosmetic
 * gating on top of a real server-side gate.
 *
 * Fail-open by design: until the endpoint responds (or if it ever fails),
 * the store holds community defaults so a self-hosted instance — or a blip
 * during startup — never hides features.
 */

import { writable } from 'svelte/store';
import axiosInstance from '$lib/axios';

type CapabilityAudience = 'user' | 'team' | 'org_admin' | 'platform';

export interface CapabilitiesState {
  edition: 'community' | 'cloud';
  loaded: boolean;
  capabilities: Record<string, boolean>;
  audience: Record<string, CapabilityAudience>;
  /**
   * The live, admin-configurable upload ceiling (`settings.MAX_UPLOAD_BYTES`) from a
   * successful `/system/capabilities` fetch: a byte count, or `null` when the admin
   * explicitly disabled it (`MAX_UPLOAD_BYTES=0`). `undefined` until we actually know —
   * before the first fetch resolves, or if it failed. Deliberately NOT defaulted to a
   * number here: `$lib/utils/uploadLimits` (the owner of the upload-limit fallback
   * constant) treats `undefined` as "fall back to the coded default", so a fetch that
   * hasn't resolved yet never reads as "no limit".
   */
  maxUploadBytes: number | null | undefined;
  /**
   * Whether the server accepts the API-mediated upload (`POST /files`, the whole file
   * streamed through the API). `false` only when the server explicitly says so; the
   * upload service must then never fall back to it from the presigned path. Anything
   * else — not yet fetched, fetch failed, an older server without the field — keeps
   * today's behaviour (fallback allowed).
   */
  apiMediatedUploadEnabled?: boolean;
  /**
   * Whether this deployment is multi-tenant (issue #1122). **Fail-closed**, unlike the
   * rest of this store: `'multi'`/`'single'` only when the server said exactly that;
   * `undefined` before the fetch, on a failed fetch and on an older backend. Support-access
   * UI renders only for `'multi'`, and must not be gated through `isCapabilityEnabled`
   * (fail-open), which would show it on a community install whose fetch failed.
   */
  tenancyMode?: 'single' | 'multi';
}

const COMMUNITY_DEFAULTS: CapabilitiesState = {
  edition: 'community',
  loaded: false,
  capabilities: {},
  audience: {},
  maxUploadBytes: undefined,
  apiMediatedUploadEnabled: true,
};

export const capabilities = writable<CapabilitiesState>(COMMUNITY_DEFAULTS);

/**
 * True unless the backend explicitly disabled the key. Unknown keys default
 * to enabled (fail-open) — the cloud resolver explicitly sets false for
 * every surface it hides.
 *
 * This is the OPPOSITE of the backend's `capability_enabled`, which returns
 * false for an unknown key (fail-closed). The asymmetry is intentional (a
 * blank/failed capabilities fetch must not blank the self-hosted UI) but it
 * hides drift: a `cap:` key the backend has never declared renders here
 * forever and vanishes the moment someone declares it as `False`. Hence
 * `backend/tests/unit/core/test_capability_contract.py`, which pins every `cap:`
 * string in SettingsModal.svelte to a declared backend capability.
 */
export function isCapabilityEnabled(state: CapabilitiesState, key: string): boolean {
  return state.capabilities[key] !== false;
}

/**
 * Drop the fetched capability map back to community defaults (`loaded: false`).
 *
 * Registered in `$lib/session/clearUserState`. Without it, the cloud edition
 * leaked one user's TIER-SCOPED capability map into the next session on the same
 * tab: the map is per viewer (the backend also overlays platform surfaces for staff,
 * issue #1274), and the sign-in flows in `stores/auth/auth.ts` re-fetch it once a session
 * exists, so User B would otherwise keep seeing User A's enabled surfaces until that
 * fetch lands.
 *
 * Resetting to `loaded: false` (not `loaded: true`) is deliberate: consumers that
 * wait for `loaded` must wait for the NEXT user's fetch, not read the fail-open
 * empty map as an authoritative answer.
 *
 * It also orphans any fetch still in flight: that answer was scoped to the session being
 * torn down and must not land in the next one (see `loadCapabilities`).
 */
export function resetCapabilities(): void {
  generation++;
  inFlight = null;
  capabilities.set({ ...COMMUNITY_DEFAULTS, capabilities: {}, audience: {} });
}

// Bumped by `resetCapabilities()`. A response is applied only if the generation it was
// requested under is still current, so a logout (or a login that wipes state) while a fetch is
// in flight cannot write the previous session's tier-scoped map into the next one.
let generation = 0;
let inFlight: Promise<void> | null = null;

/**
 * Fetch the capability map. Concurrent callers share ONE request (login and a session restore
 * can overlap); a call after it settles fetches again, because the map is scoped to the
 * signed-in user and a fresh login must re-read it.
 */
export function loadCapabilities(): Promise<void> {
  if (!inFlight) {
    const request: Promise<void> = fetchCapabilities(generation).finally(() => {
      if (inFlight === request) inFlight = null;
    });
    inFlight = request;
  }
  return inFlight;
}

// Explicit `null` (admin disabled the limit) must survive as `null`, not fall into the
// "unknown" bucket — only an actually missing/malformed field does.
function maxUploadBytesFrom(raw: unknown): number | null | undefined {
  if (raw === null) return null;
  return typeof raw === 'number' ? raw : undefined;
}

function tenancyModeFrom(raw: unknown): CapabilitiesState['tenancyMode'] {
  return raw === 'multi' || raw === 'single' ? raw : undefined;
}

function stateFromResponse(data: Record<string, unknown> | undefined): CapabilitiesState {
  return {
    edition: data?.edition === 'cloud' ? 'cloud' : 'community',
    loaded: true,
    capabilities: (data?.capabilities as CapabilitiesState['capabilities']) ?? {},
    audience: (data?.audience as CapabilitiesState['audience']) ?? {},
    maxUploadBytes: maxUploadBytesFrom(data?.max_upload_bytes),
    apiMediatedUploadEnabled: data?.api_mediated_upload_enabled !== false,
    tenancyMode: tenancyModeFrom(data?.tenancy_mode),
  };
}

async function fetchCapabilities(requestedUnder: number): Promise<void> {
  try {
    const response = await axiosInstance.get('/system/capabilities');
    if (requestedUnder !== generation) return;
    capabilities.set(stateFromResponse(response.data));
  } catch {
    if (requestedUnder !== generation) return;
    // Fail-open for feature visibility (community defaults, everything shown), but NOT
    // for the upload ceiling: `maxUploadBytes` stays `undefined` so
    // `$lib/utils/uploadLimits` falls back to its own coded default rather than reading
    // a failed fetch as "no limit".
    capabilities.set({ ...COMMUNITY_DEFAULTS, loaded: true });
  }
}
