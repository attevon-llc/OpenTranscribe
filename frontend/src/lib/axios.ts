import axios, { type AxiosError, type InternalAxiosRequestConfig } from 'axios';
import { isCloudEdition } from '$lib/edition';
import { parseRetryAfter } from '$lib/utils/retryAfter';
import {
  isSessionEndingCode,
  SUPPORT_ERROR_TOAST,
  supportGrantErrorCode,
} from '$lib/supportAccess/errors';
import { SUPPORT_GRANT_HEADER, getSupportAccessHeaders } from '$lib/supportAccess/headers';
import { replayAfterTransportFailure } from '$lib/utils/networkRetry';

/**
 * The transport for one request: axios's default (XHR in a browser), except that a request
 * asking for `fetchOptions.keepalive` goes over fetch, because XHR has no keepalive and is
 * cancelled when the page unloads. The session refresh relies on it
 * (`$lib/auth/sessionRefresh`): its answer carries the only copy of the rotated cookie.
 */
export function pickAdapter(config: InternalAxiosRequestConfig) {
  const keepalive = (config.fetchOptions as { keepalive?: unknown } | undefined)?.keepalive;
  return axios.getAdapter(keepalive === true ? 'fetch' : axios.defaults.adapter, config)(config);
}

// Create axios instance with consistent base URL for all environments
// This ensures the same behavior in development and production with nginx
//
// Import this as the default export (`import axiosInstance from '$lib/axios'`) —
// that's the convention used by the vast majority of call sites. It is
// intentionally NOT a named export to avoid knip's "duplicate export" flag.
const axiosInstance = axios.create({
  baseURL: '/api',
  headers: {
    'Content-Type': 'application/json',
  },
  // Timeout for API requests (60s covers filter queries under heavy processing load)
  timeout: 60000,
  // Let Axios handle 4xx and 5xx as errors appropriately
  validateStatus: (status) => status >= 200 && status < 300,
  // Enable automatic redirect following
  maxRedirects: 5,
  // Send cookies with every request (httpOnly auth cookies).
  // Community: httpOnly auth cookies. Cloud: not used for auth (bearer instead),
  // but harmless to keep enabled.
  withCredentials: true,
  adapter: pickAdapter,
});

export default axiosInstance;

/**
 * Session-scoped AbortController.
 *
 * Every request that passes through axiosInstance gets this signal attached
 * (unless the caller provides their own signal). On logout, `abortAllRequests()`
 * triggers the signal, cancelling all in-flight requests and preventing their
 * responses from updating stores with stale data from the previous session.
 *
 * After abort, a fresh controller is created so the next session starts clean.
 */
let sessionAbortController = new AbortController();

/**
 * Cancel all in-flight axios requests and reset the session signal.
 * Called from `auth.ts` logout() to close the race window where a response
 * could resolve after `clearUserState()` and repopulate a store.
 */
export function abortAllRequests(reason: string = 'Session ended'): void {
  sessionAbortController.abort(reason);
  // Reset for the next session — subsequent requests get a fresh signal
  sessionAbortController = new AbortController();
}

/**
 * Type guard: distinguishes a user-cancelled request (from abortAllRequests)
 * from a real error. Use this in catch blocks to suppress error toasts when
 * a request was cancelled due to logout/navigation.
 */
export function isRequestCancelled(error: unknown): boolean {
  if (axios.isCancel(error)) return true;
  if (error && typeof error === 'object') {
    const err = error as { code?: string; name?: string; message?: string };
    if (err.code === 'ERR_CANCELED') return true;
    if (err.name === 'CanceledError') return true;
    if (err.name === 'AbortError') return true;
  }
  return false;
}

// Helper to read the csrf_token cookie (non-httpOnly, readable by JS).
// Raw-fetch callers should use getAuthHeaders() rather than this directly.
export function getCsrfToken(): string | undefined {
  return document.cookie
    .split(';')
    .find((c) => c.trim().startsWith('csrf_token='))
    ?.split('=')[1];
}

/**
 * The auth headers a request to the API needs, for whichever edition this build is.
 *
 * The ONE source of these headers: the axios request interceptor below and every
 * raw-`fetch` caller that has to bypass axios (e.g. the chat SSE stream, which
 * must read the response body incrementally) both go through here, so the two can
 * never drift apart again (issue #1035).
 *
 *  - External auth (`isCloudEdition`): a FRESH external-IdP session bearer, minted
 *    per call. These tokens are short-lived, so they are never cached, and the
 *    cookie `/auth/token/refresh` path is never used. No active external session
 *    means no header; the backend then 401s as appropriate.
 *  - Local auth: the CSRF double-submit header for mutating methods, paired with
 *    the httpOnly auth cookies the browser attaches itself.
 */
export async function getAuthHeaders(method: string | undefined): Promise<Record<string, string>> {
  if (isCloudEdition) {
    try {
      const { getSessionToken } = await import('$lib/cloud');
      const sessionToken = await getSessionToken();
      return sessionToken ? { Authorization: `Bearer ${sessionToken}` } : {};
    } catch {
      return {};
    }
  }

  if (['post', 'put', 'patch', 'delete'].includes((method || '').toLowerCase())) {
    const csrfToken = getCsrfToken();
    if (csrfToken) return { 'X-CSRF-Token': csrfToken };
  }
  return {};
}

// Request interceptor: auth headers + session abort signal
axiosInstance.interceptors.request.use(
  async (config) => {
    for (const [name, value] of Object.entries(await getAuthHeaders(config.method))) {
      config.headers[name] = value;
    }

    // Support-access grant (issue #1122): same-origin relative API URLs only, never the
    // auth/system/lifecycle/chat/admin routes. See $lib/supportAccess/headers.
    for (const [name, value] of Object.entries(getSupportAccessHeaders(config.url))) {
      config.headers[name] = value;
    }

    // Attach the session abort signal so logout can cancel this request.
    // Skip if the caller already provided their own signal (e.g. prefetch
    // utilities that manage their own cancellation lifecycle) or if the
    // request is an auth endpoint that should never be cancelled by logout
    // (the logout endpoint itself must complete).
    const url = config.url || '';
    const isAuthEndpoint =
      url.includes('/auth/logout') ||
      url.includes('/auth/token/refresh') ||
      url.includes('/auth/login');
    if (!config.signal && !isAuthEndpoint) {
      config.signal = sessionAbortController.signal;
    }

    return config;
  },
  (error) => {
    console.error('[Axios] Request error:', error);
    return Promise.reject(error);
  }
);

/**
 * React to a support-access error code (issue #1122) on a request that carried the grant.
 *
 * Session-ending codes (the grant itself is dead) end the session. The three "this action is
 * refused but the grant is fine" codes only toast. Anything without a code, such as an
 * ordinary out-of-tenant 403/404, passes through untouched. The caller still rejects.
 */
async function handleSupportGrantError(error: {
  config?: { headers?: { get?: (name: string) => unknown } & Record<string, unknown> };
}): Promise<void> {
  const code = supportGrantErrorCode(error);
  if (!code) return;
  const headers = error.config?.headers;
  const carried = typeof headers?.get === 'function' ? headers.get(SUPPORT_GRANT_HEADER) : null;
  if (!carried) return;
  try {
    if (isSessionEndingCode(code)) {
      const { supportSession } = await import('$stores/supportAccess/supportSession');
      const reason =
        code === 'support_grant_revoked'
          ? 'revoked'
          : code === 'support_grant_expired'
            ? 'expired'
            : 'invalid';
      await supportSession.end(reason);
      return;
    }
    const key = SUPPORT_ERROR_TOAST[code];
    if (key) {
      const [{ toastStore }, { t }, { get }] = await Promise.all([
        import('$stores/toast'),
        import('$stores/locale'),
        import('svelte/store'),
      ]);
      toastStore.error(get(t)(key));
    }
  } catch {
    // Reporting must never mask the original API error.
  }
}

/** The 403 body `DemoReadOnlyMiddleware` answers every refused write with. */
function isDemoReadOnlyRefusal(error: {
  response?: { status?: number; data?: { detail?: { code?: string } } };
}): boolean {
  return error.response?.status === 403 && error.response.data?.detail?.code === 'demo_read_only';
}

async function reportDemoReadOnlyRefusal(error: Parameters<typeof isDemoReadOnlyRefusal>[0]) {
  if (!isDemoReadOnlyRefusal(error)) return;
  try {
    const [{ toastStore }, { t }, { get }] = await Promise.all([
      import('$stores/toast'),
      import('$stores/locale'),
      import('svelte/store'),
    ]);
    toastStore.readOnlyRefusal(get(t)('demo.readOnlyToast'));
  } catch {
    // Reporting must never mask the original API error.
  }
}

// Token refresh state — shared across concurrent 401s so only one refresh fires
let isRefreshing = false;
let refreshQueue: Array<{
  resolve: (value?: unknown) => void;
  reject: (reason?: unknown) => void;
}> = [];

function processQueue(error: unknown | null) {
  refreshQueue.forEach((p) => (error ? p.reject(error) : p.resolve()));
  refreshQueue = [];
}

interface ErrorBody {
  detail?: string | { code?: string };
}
type ApiError = AxiosError<ErrorBody> & { retryAfterSeconds?: number };
type RetriableRequest = InternalAxiosRequestConfig & { _retry?: boolean };

// Rate limited (issue #788): parse Retry-After ONCE, here, and attach it to
// the error rather than popping UI ourselves. Axios lower-cases header
// keys (unlike `fetch`'s case-insensitive `Headers.get`), hence the
// literal 'retry-after'. Attaching rather than toasting avoids a double
// toast when a caller ALSO calls `handleApiError` (`$lib/utils/apiError`,
// which reads `retryAfterSeconds` off the error to render the wait hint)
// or renders its own inline message (e.g. `stores/auth/auth.ts`'s login/MFA
// 429 arms) — this module has no way to know which a given call site does,
// so it must not assume neither.
function attachRetryAfter(error: ApiError): void {
  if (error.response?.status !== 429) return;
  const retryAfterSeconds = parseRetryAfter(error.response.headers?.['retry-after']);
  if (retryAfterSeconds !== null) {
    error.retryAfterSeconds = retryAfterSeconds;
  }
}

// Quota exceeded (cloud edition): the backend returns HTTP 402 when an upload
// would push the org over its plan limit. Pop the shared QuotaExceededModal +
// upgrade CTA. The caller still rejects so its catch runs (no double toast — the
// modal carries the message). Lazy-imported to avoid pulling cloud stores into
// the community bundle's eager graph.
async function showQuotaModal(error: ApiError): Promise<void> {
  try {
    const detail = error.response?.data?.detail;
    const message = typeof detail === 'string' ? detail : '';
    const { showQuotaExceeded } = await import('$lib/cloud');
    showQuotaExceeded(message);
  } catch {
    // Modal trigger failed — fall through to normal rejection.
  }
}

// Log server errors (5xx) - client errors are often expected
function logServerError(error: ApiError): void {
  const response = error.response;
  if (response && response.status >= 500) {
    console.error(
      `Server error for ${error.config?.url}: ${response.status} - ${JSON.stringify(response.data)}`
    );
  }
}

// Cloud edition: there is NO cookie refresh token. The hosted IdP mints a
// fresh short-lived bearer on the next request, so a 401 here means the
// external session is gone (or the token was rejected) — bounce to login
// rather than attempting the cookie /auth/token/refresh flow.
async function handleCloudError(error: ApiError): Promise<never> {
  // The server refused the session as older than the absolute timeout (#1106).
  // The provider's own session is still live, so a bare redirect to /login
  // would sign straight back in: end it through the timeout path instead.
  const detail = error.response?.data?.detail;
  if (
    error.response?.status === 401 &&
    typeof detail === 'object' &&
    detail?.code === 'session_expired'
  ) {
    const { expireSessionNow } = await import('$lib/auth/sessionTimeouts');
    expireSessionNow('absolute');
    return Promise.reject(error);
  }
  if (
    error.response?.status === 401 &&
    typeof window !== 'undefined' &&
    !window.location.pathname.startsWith('/login')
  ) {
    const { authStore } = await import('$stores/auth/auth');
    authStore.reset();
    window.location.href = '/login';
  }
  logServerError(error);
  return Promise.reject(error);
}

// Auth endpoints never trigger a refresh: they ARE the session, or run before one exists.
// Forced MFA enrolment authenticates with a bearer half-token and there is no refresh cookie
// to spend, so a 401 there means the half-token is spent or expired and refreshing is a
// guaranteed-useless round-trip.
const NO_REFRESH_URL_PARTS = [
  '/auth/login',
  '/auth/token/refresh',
  '/auth/me',
  '/auth/mfa/setup',
  '/auth/mfa/verify-setup',
];

// Auto-refresh: a 401 on a request that has not already been retried and is not an auth call.
function shouldRefreshSession(error: ApiError, originalRequest: RetriableRequest): boolean {
  return (
    error.response?.status === 401 &&
    !!originalRequest &&
    !originalRequest._retry &&
    !NO_REFRESH_URL_PARTS.some((part) => originalRequest.url?.includes(part))
  );
}

async function refreshAndRetry(originalRequest: RetriableRequest): Promise<unknown> {
  if (isRefreshing) {
    // Another refresh is in progress — queue this request
    return new Promise((resolve, reject) => {
      refreshQueue.push({ resolve, reject });
    }).then(() => axiosInstance(originalRequest));
  }

  originalRequest._retry = true;
  isRefreshing = true;

  try {
    // Coordinated with every other tab (one refresh at a time, skipped when another
    // tab already did it): the shared refresh cookie can be spent only once.
    const { refreshSession } = await import('$lib/auth/sessionRefresh');
    await refreshSession();

    // Refresh succeeded — new cookies are set, retry queued requests
    processQueue(null);

    // Retry the original failed request
    return axiosInstance(originalRequest);
  } catch (refreshError) {
    // Refresh failed — session is truly expired, redirect to login
    processQueue(refreshError);

    // Lazy import to avoid circular dependency
    const { authStore } = await import('$stores/auth/auth');
    authStore.reset();

    // Only redirect if we're not already on the login page
    if (typeof window !== 'undefined' && !window.location.pathname.startsWith('/login')) {
      window.location.href = '/login';
    }

    return Promise.reject(refreshError);
  } finally {
    isRefreshing = false;
  }
}

// Response interceptor — auto-refresh on 401, log 5xx
axiosInstance.interceptors.response.use(
  (response) => response,
  async (error) => {
    // Suppress cancelled-request errors — they're expected on logout/navigation
    // and should not trigger 401 refresh or error logging.
    if (isRequestCancelled(error)) {
      return Promise.reject(error);
    }

    // No response at all on a safe method: replayed once (see $lib/utils/networkRetry).
    const replayed = replayAfterTransportFailure(error, (config) => axiosInstance(config));
    if (replayed) return replayed;

    await handleSupportGrantError(error);
    await reportDemoReadOnlyRefusal(error);
    attachRetryAfter(error);

    // Server busy (scale foundations): a 503 with Retry-After never reaches the 401 refresh /
    // sign-out paths below. The policy lives in $lib/utils/busyRetry, loaded on first use.
    if (error.response?.status === 503) {
      const { handleBusy } = await import('$lib/utils/busyRetry');
      const handled = handleBusy(error, (config) => axiosInstance(config));
      if (handled) return handled;
    }

    if (isCloudEdition && error.response?.status === 402) {
      await showQuotaModal(error);
      return Promise.reject(error);
    }
    if (isCloudEdition) return handleCloudError(error);

    const originalRequest = error.config;
    if (shouldRefreshSession(error, originalRequest)) return refreshAndRetry(originalRequest);

    logServerError(error);
    return Promise.reject(error);
  }
);
