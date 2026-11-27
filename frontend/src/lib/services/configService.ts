import axiosInstance from '$lib/axios';
import { hostIdentity, sourceOrigin } from '$lib/utils/mediaHost';

export type ProtectedMediaAuthConfig = {
  hosts: string[];
  hosts_with_stored_credentials?: string[];
  auth_type: string;
  fields: { name: string; label: string; type: string }[];
};

// Session cache. `generation` lets a reset invalidate a request that is still in flight.
let cachedConfigs: ProtectedMediaAuthConfig[] = [];
let isLoaded = false;
let pendingLoad: Promise<void> | null = null;
let generation = 0;

/**
 * Fetch the protected-media auth configuration once per session. Concurrent callers share
 * one request. A failed fetch is logged and cached as an empty list (no retry until reset).
 */
export function loadProtectedMediaAuthConfig(): Promise<void> {
  if (isLoaded) return Promise.resolve();
  if (pendingLoad) return pendingLoad;

  const startedAt = generation;
  const isCurrent = () => startedAt === generation;

  pendingLoad = axiosInstance
    .get('/system/config/protected-media-auth')
    .then((response) => {
      if (isCurrent()) {
        cachedConfigs = response.data ?? [];
        isLoaded = true;
      }
    })
    .catch((error) => {
      if (isCurrent()) {
        console.error('Failed to load protected media auth config:', error);
        cachedConfigs = [];
        isLoaded = true;
      }
    })
    .finally(() => {
      if (isCurrent()) pendingLoad = null;
    });

  return pendingLoad;
}

/**
 * Drop the cached configuration (it carries per-user stored-credential hosts) so the next
 * load refetches. Any request already in flight is discarded when it settles.
 */
export function resetProtectedMediaAuthConfig(): void {
  cachedConfigs = [];
  isLoaded = false;
  pendingLoad = null;
  generation += 1;
}

/**
 * Find the auth configuration whose host list contains the URL's origin. Only scheme, host
 * and port are compared; path, query and userinfo never influence the match.
 */
export function getAuthConfigForUrl(url: URL): ProtectedMediaAuthConfig | null {
  const identity = hostIdentity(url.host, url.protocol);
  if (identity === null) return null;

  const wantedOrigin = `${url.protocol}//${identity}`;
  const match = cachedConfigs.find((config) =>
    (config.hosts ?? []).some((entry) => sourceOrigin(entry) === wantedOrigin)
  );
  return match ?? null;
}
