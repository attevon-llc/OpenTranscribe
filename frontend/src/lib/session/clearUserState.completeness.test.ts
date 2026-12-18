/**
 * COMPLETENESS meta-test for `$lib/session/clearUserState`.
 *
 * DEFECT THIS CATCHES: `clearUserState()` is documented as the single source of
 * truth for session teardown, but nothing enforced that. `apiCache.clear()` was
 * missing from it for the entire life of the module — User B, logging in in the
 * same tab, saw User A's file list, tags, collections, speakers and groups for
 * up to the 5-minute TTL — and `capabilities` was missing too, leaking one
 * cloud user's TIER-SCOPED capability map into the next session. Both survived
 * review because a missing registration looks like nothing at all.
 *
 * So this test does not hand-list the stores. It ENUMERATES the candidates from
 * source with four detectors (below) and fails when a candidate is neither
 * registered in `clearUserState.ts` nor exempted here with a written reason.
 * Add a store with module-level user state and this test goes red on the commit
 * that adds it.
 *
 * The exemption list is checked in BOTH directions: an exemption whose module no
 * longer matches any detector is itself a failure, because a stale exemption is
 * how this kind of list rots into a rubber stamp.
 */

import { describe, it, expect } from 'vitest';
import { readdirSync, statSync, readFileSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';
import { defined } from '$testMocks/defined';

const SRC = resolve(__dirname, '../..');
const CLEAR_USER_STATE = join(SRC, 'lib/session/clearUserState.ts');

/** Directories that can hold module-level session state. */
const SCAN_ROOTS = ['stores', 'lib'];

/**
 * Modules that match a detector but hold NO user-session state.
 *
 * Every entry needs a reason, and the reason must say *why the previous user's
 * data cannot survive here* — "not important" is not a reason. Keys are
 * `src`-relative, extension-less.
 */
const EXEMPT: Record<string, string> = {
  'lib/utils/domId':
    'A counter that numbers element ids for label/aria wiring; it never holds user data, and ' +
    'an id stays unique across a session change because the counter only grows.',
  'lib/utils/chatMarkdownExtensions':
    'Caches the lazily imported KaTeX library itself (static code, identical for every user); ' +
    'no user data is held, so it is safe to survive a session change.',
  'lib/auth/sessionRefresh':
    'Holds the cross-tab refresh coordinator: a timestamp of the last refresh any tab made and ' +
    'the in-flight refresh promise. No user data; a timestamp from a previous session only ' +
    'means "a refresh already happened since then", which is still true after a sign-in.',
  'lib/gallery/fileMapUpdates':
    'Stateless helpers and constant tables. The detector matched `clearInterval`, but the ' +
    'interval and the processed-id set live in a closure created per page mount and are torn ' +
    'down by the returned stop function, so nothing survives a session change.',
  'lib/settings/recordingSettings':
    'Stateless API wrappers; the name `resetRecording` matched the detector, but it resets ' +
    'the server-side setting and holds no module-level data.',
  'lib/trash/galleryTrash':
    'Stateless helpers; `clearSelection` is a hook parameter passed by the caller, not a ' +
    'store held here. The Undo closure is per delete and unreachable after the toast ends.',
  // ── Reset by a different, deliberate mechanism in logout() ──
  'stores/auth/auth':
    'authStore.reset() is called explicitly by logout() and every failed-login path; ' +
    'clearUserState must NOT reset auth or it would race the caller.',
  'lib/axios':
    'sessionAbortController / isRefreshing / refreshQueue are reset by abortAllRequests(), ' +
    'which logout() calls before clearUserState() precisely so in-flight responses cannot ' +
    'repopulate a store afterwards.',
  'lib/auth/passwordPolicy':
    'Caches the deployment-wide password policy (GET /auth/password-policy, served to ' +
    'unauthenticated visitors on the register page). It is identical for every user, so ' +
    'the previous user cannot leak anything through it.',
  'lib/auth/sessionProbe':
    'The only module-level state is `wake`, the resolver of the pending retry-backoff timer ' +
    'for the session probe, and the `unreachable` flag. Neither holds a user or a response: ' +
    'the probe runs before any session exists and the flag is cleared by the next answer.',
  'lib/gallery/prefetch':
    'inflight / failedCache only hold file UUIDs and timestamps, and every prefetch request ' +
    'goes through axiosInstance without its own signal, so abortAllRequests() cancels them ' +
    'before clearUserState() runs. No response body is retained here.',
  'lib/services/downloadNotifications':
    'The only module-level state is `unsubscribe`, a handle to its OWN subscription on ' +
    '`downloadStore` — never user data (issue #569). `downloadStore.reset()` is already ' +
    'registered above, so on logout the store this bridge mirrors goes to `{}` and the next ' +
    'tick has zero entries to push. Tearing the subscription itself down on logout would ' +
    'require re-establishing it on the next login within the same tab, and nothing currently ' +
    'calls `initDownloadNotifications()` a second time (it only runs once, from ' +
    "`+layout.svelte`'s `onMount`) — doing so would silently stop bridging downloads for " +
    'User B after an in-tab logout/login, which is a real regression the always-empty-anyway ' +
    'teardown would not be worth risking.',

  'lib/auth/idleGuard':
    'Pure factory: every timer, listener and channel lives on the instance ' +
    'createIdleGuard() returns, and the only instance is held by ' +
    'lib/auth/sessionTimeouts, which IS registered (stopSessionTimeouts). The ' +
    'detector matched the `clearInterval(tick)` call inside the factory, not module state.',
  'lib/fileDetail/wordSync':
    'Pure factory: the ticker, segment lookup and highlighter live on the instance ' +
    'createWordSync() returns, held only by TranscriptSegmentList.svelte, whose onDestroy ' +
    'calls wordSync.destroy(). The detector matched the `clear()`-style members of the ' +
    'instance interface, not module state.',
  'lib/transcriptCore/wordHighlight':
    'Pure factories: each Highlight registered in CSS.highlights belongs to the instance ' +
    'createWordHighlighter()/createRangesHighlighter() returns, and TranscriptSegmentList.svelte ' +
    'destroys both in onDestroy (destroy() clears the ranges and deletes the registration). ' +
    'The detector matched the `clear(): void` interface member, not module state.',
  'lib/chat/revealPacer':
    'RevealPacer is a CLASS with instance state only — there is no module-level ' +
    'instance. Each ChatTracePanel constructs its own and it is discarded with the ' +
    'component, so no previous user’s data can survive here. The detector matched ' +
    'on the `reset()` method name, not on real module state. It also holds only ' +
    'node keys and reveal timings, never trace content.',
  'lib/settings/recordingForm':
    'Per-modal factory: the form values and flags are a store created by createRecordingForm() ' +
    'in each SettingsModal mount and discarded with it; the modal reloads from the server on open. ' +
    'The detector matched the reset() method, a server call that restores the defaults, not ' +
    'module-level state.',
  'lib/users/accountSessionActions':
    'Pure factory: the only state (`pendingUuid`, the row with an action in flight) is a ' +
    'store created per createAccountActions() call and handed in. UserManagementTable makes ' +
    'one per mount and it is discarded with the component, so nothing outlives the session. ' +
    'The detector matched the `resetUserMFA` action name, which is an HTTP POST, not a ' +
    'teardown API.',
  'lib/users/invitationsController':
    'Pure factory: the invitation list, form and flags are stores created per ' +
    'createInvitationsController() call, one per UserManagementTable mount, discarded with ' +
    'the component. The detector matched the `resetForm` method, which empties that ' +
    "instance's own form; there is no module-level instance.",

  // ── Covered transitively by a registered module ──
  'lib/supportAccess/headers':
    'activeGrantUuid is written only by stores/supportAccess/supportSession, which IS registered: ' +
    "clearUserState calls supportSession.end('logout'), and end() sets it to null.",
  'lib/services/uploadService':
    'uploadService.reset() is called by uploadsStore.reset(), which IS registered.',

  // ── Server-side reset endpoints, not module state ──
  'lib/api/admin':
    '`clear_legal_hold` is a POST BODY KEY sent to `/admin/files/{uuid}/release` (issue #576), ' +
    'matching the backend Pydantic field name verbatim — not a store-teardown API. The ' +
    'detector matched the object-literal key syntax `clear_legal_hold:`, which happens to ' +
    'fit the reset/clear-prefix heuristic. AdminApi holds no module-level state at all.',
  'lib/api/downloadSettings': 'resetDownloadSettings() is an HTTP DELETE, not module state.',
  'lib/api/organizationContext': 'resetOrganizationContext() is an HTTP DELETE, not module state.',
  'lib/api/redactionSettings': 'resetRedactionSettings() is an HTTP DELETE, not module state.',
  'lib/api/speakerAttributeSettings':
    'resetSpeakerAttributeSettings() is an HTTP DELETE, not module state.',
  'lib/api/transcriptionSettings':
    'resetTranscriptionSettings() is an HTTP DELETE, not module state.',

  // ── Per-instance state created by a factory, not module-level ──
  'lib/api/chatStream':
    'resetWatchdog() is a local closure inside a single stream call; the stream itself is ' +
    'aborted by chatStore.reset(), which IS registered.',
  'lib/services/stallWatchdog': 'Timer handles only, owned by the caller that started them.',
  'lib/fileDetail/downloadStream':
    'createDownloadStreamManager() is a FACTORY — the downloadStreams/downloadTimeouts Maps ' +
    'are created fresh per call inside the function closure, not at module scope. Each ' +
    'file-detail page mount gets its own manager and calls cleanup() from onDestroy, which ' +
    'closes every EventSource and clears every timer before the page (and any session) ends. ' +
    "No previous user's data can survive here between sessions.",
  'stores/notifications/websocketNotifications':
    'createNotificationActions() is a FACTORY bound to the websocket store; it holds no ' +
    'module-level state. The list lives in websocketStore, whose clearAll() clearUserState ' +
    'already calls.',
  'lib/fileDetail/pageTimers':
    'createPageTimers() is a FACTORY: the pending timer handles live in its closure, one per ' +
    'file-detail page mount, and destroy() (called from that page’s onDestroy) cancels them. ' +
    '`clearTimeout` is the global, not a reset of module state. No user data is held.',
  'lib/fileDetail/mediaStream':
    'createMediaStream() is a FACTORY: its only state is the URL refresher handle, stopped by ' +
    'the page’s onDestroy. `clearMediaUrlCache` is a call INTO lib/api/mediaUrl, which owns ' +
    'that cache; this module holds no URL itself.',
  'lib/fileDetail/segmentEdit':
    'clearProcessedVideoCache() is an HTTP DELETE of the server’s processed-video cache, not ' +
    'module state; the module holds no state of its own (editor state is the page’s).',
  'lib/fileDetail/speakerBulkSave':
    'Stateless: performBulkSave() is a plain async function over the page context it is ' +
    'handed. The detector matched its clearProcessedVideoCache() call, an HTTP DELETE of the ' +
    'server’s processed-video cache, not module state.',
  'lib/chat/streamActions':
    'Per-store factory: the stream bookkeeping (AbortController, pending context) lives in ' +
    'the ChatSession that stores/chat/chat creates, and chatStore.reset(), which IS registered, ' +
    'aborts and clears it. The detector matched `reset: false`, a SvelteKit goto() option.',
  'lib/fileDetail/speakerSave':
    'createSpeakerSaveFlow() is a FACTORY: the profile-decision queue and bulk decisions live ' +
    'in its closure, one per file-detail page mount, and die with the page. resetBulkState() ' +
    'clears that closure; its cache-clearing call is an HTTP DELETE, not module state.',

  // ── Deployment/system state, identical for every user ──
  'lib/services/llmService':
    'statusCache holds the deployment-wide LLM availability probe (/llm/status), which is not ' +
    'user-scoped; re-fetching per session would be a needless request.',
  'lib/i18n/index':
    'loadedLanguages / inFlightLoads hold locale CHUNKS. Locale is a preserved preference, and ' +
    'a translation bundle contains no user data.',
  'lib/app/monitoring':
    'initialized is a one-shot bootstrap flag; re-running init on logout would double-register ' +
    'error handlers.',
  'lib/utils/chatMarkdown':
    'hookInstalled tracks a process-global DOMPurify hook. Removing it on logout would leave ' +
    'the next session sanitising with a weaker profile.',

  // ── Pure UI state with no user data ──
  'lib/ui/scrollLock':
    'A nesting counter for overflow:hidden. Reset per navigation by afterNavigate.',
  'stores/notifications/notificationRetention':
    'The retention choice is a browser UI preference (like theme/locale) and is kept on ' +
    'purpose: it holds no user data. The only per-session value, the cleared-notice count, ' +
    'is reset by websocketStore.clearAll(), which clearUserState already calls.',
  'stores/toast': 'toastCounter is a monotonic id source; toastStore.clear() IS registered.',
  'stores/live/recording':
    'The module-level `toastStore` binding is an imported reference, not state; the recording ' +
    'blob and tracks ARE cleared via recordingManager, which is registered.',

  // ── Stateless helpers whose names or calls merely resemble teardown ──
  'lib/mediaSearch/previewMedia':
    "Stateless: openPreviewMedia calls the media URL cache's clear for ONE file before fetching " +
    'a fresh URL; it holds no cache of its own.',
  'lib/mediaSearch/searchParams':
    "Stateless: resetStoreFilters() empties the search store's filters, and searchStore is " +
    'already cleared on session change through clearUserState.',
  'lib/settings/llmConfigForm':
    'Stateless: `clear_aws_credentials` is a field of the LLM config form payload, not a ' +
    'teardown member; the form itself lives in the modal component.',

  // ── Self ──
  'lib/session/clearUserState':
    'The module under test. It holds no state of its own — it only orchestrates the others.',
};

// ─────────────────────────────────────────────────────────────────────────────
// Mechanical enumeration
// ─────────────────────────────────────────────────────────────────────────────

function walk(dir: string, acc: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    const p = join(dir, entry);
    if (statSync(p).isDirectory()) {
      walk(p, acc);
    } else if (/\.(ts|js)$/.test(p) && !/\.(test|spec)\.(ts|js)$/.test(p) && !/\.d\.ts$/.test(p)) {
      acc.push(p);
    }
  }
  return acc;
}

/** `src`-relative, extension-less module id: `src/stores/toast.ts` → `stores/toast`. */
function moduleId(absPath: string): string {
  return relative(SRC, absPath)
    .replace(/\\/g, '/')
    .replace(/\.(ts|js)$/, '');
}

interface Candidate {
  id: string;
  signals: string[];
}

/**
 * Four detectors, in the order the review specified. Each answers "could the
 * previous user's data still be sitting in this module after logout?".
 */
function detect(source: string): string[] {
  const signals: string[] = [];

  // 1. Exported top-level clear*/reset* function — a module announcing it holds
  //    resettable state.
  const exportedResets = [
    ...source.matchAll(/export\s+(?:async\s+)?function\s+((?:clear|reset)[A-Za-z0-9_]*)/g),
  ].map((m) => defined(m[1]));
  if (exportedResets.length) signals.push(`exported-fn:${[...new Set(exportedResets)].join(',')}`);

  // 2. A store-API surface member named clear*/reset* (object-literal method or
  //    shorthand). This is how every `create*Store()` factory exposes teardown.
  const apiMembers = [...source.matchAll(/^\s{2,6}((?:reset|clear)[A-Za-z0-9_]*)\s*[(:,]/gm)].map(
    (m) => defined(m[1])
  );
  if (apiMembers.length) signals.push(`store-api:${[...new Set(apiMembers)].join(',')}`);

  // 3. Module-level Map/Set/WeakMap bound to a lowercase name — a cache. An
  //    UPPER_SNAKE name is a constant lookup table, not state.
  const caches = [
    ...source.matchAll(
      /^(?:const|let)\s+([a-z][A-Za-z0-9_$]*)(?::[^=]+)?\s*=\s*new\s+(?:Map|Set|WeakMap)/gm
    ),
  ].map((m) => defined(m[1]));
  if (caches.length) signals.push(`module-cache:${[...new Set(caches)].join(',')}`);

  // 4. Module-level `let` — mutable state that outlives every component.
  const lets = [...source.matchAll(/^let\s+([A-Za-z0-9_$]+)/gm)].map((m) => defined(m[1]));
  if (lets.length) signals.push(`module-let:${[...new Set(lets)].join(',')}`);

  return signals;
}

function enumerateCandidates(): Candidate[] {
  const files = SCAN_ROOTS.flatMap((root) => walk(join(SRC, root)));
  const candidates: Candidate[] = [];
  for (const file of files.sort()) {
    const signals = detect(readFileSync(file, 'utf8'));
    if (signals.length) candidates.push({ id: moduleId(file), signals });
  }
  return candidates;
}

/** Module ids that `clearUserState.ts` dynamically imports. */
function registeredModules(): Set<string> {
  const source = readFileSync(CLEAR_USER_STATE, 'utf8');
  const specs = [...source.matchAll(/import\(\s*['"]([^'"]+)['"]\s*\)/g)].map((m) => defined(m[1]));
  return new Set(specs.map((s) => s.replace(/^\$stores\//, 'stores/').replace(/^\$lib\//, 'lib/')));
}

// ─────────────────────────────────────────────────────────────────────────────

describe('clearUserState completeness', () => {
  const candidates = enumerateCandidates();
  const registered = registeredModules();

  it('finds candidate modules at all (a broken detector would report a clean sweep)', () => {
    // Calibration guard, in the spirit of the auditors' --selftest: if the
    // detectors stopped matching, every assertion below would pass vacuously.
    expect(candidates.length).toBeGreaterThan(25);
    expect(registered.size).toBeGreaterThan(15);
  });

  it('registers the two stores whose omission caused the known leaks', () => {
    // apiCache: User B saw User A's file list/tags/collections for the 5 min TTL.
    expect(registered.has('lib/api/apiCache')).toBe(true);
    // capabilities: cloud User B inherited User A's tier-scoped surface map.
    expect(registered.has('stores/capabilities')).toBe(true);
  });

  it('registers the privacy-policy cache (issue #1280), which holds the previous tenant’s policy', () => {
    expect(registered.has('stores/privacy/privacyPolicy')).toBe(true);
    // And it really is a detected candidate, so the "registered or exempted" sweep covers it
    // rather than the store silently falling outside the detectors.
    expect(candidates.map((c) => c.id)).toContain('stores/privacy/privacyPolicy');
  });

  it('every module holding module-level state is registered or exempted with a reason', () => {
    const unaccounted = candidates
      .filter((c) => !registered.has(c.id) && !(c.id in EXEMPT))
      .map((c) => `${c.id}  [${c.signals.join(' | ')}]`);

    expect(
      unaccounted,
      'These modules hold module-level state but are not cleared on session change. ' +
        'Register them in src/lib/session/clearUserState.ts, or add an entry to EXEMPT in ' +
        'this file explaining why the previous user’s data cannot survive there.'
    ).toEqual([]);
  });

  it('has no stale exemptions (an exemption for a module that no longer matches)', () => {
    const candidateIds = new Set(candidates.map((c) => c.id));
    const stale = Object.keys(EXEMPT).filter((id) => !candidateIds.has(id));
    expect(
      stale,
      'These EXEMPT entries no longer match any detector — the module was deleted, renamed, or ' +
        'its state removed. Delete the entry so the list keeps meaning something.'
    ).toEqual([]);
  });

  it('every exemption states a reason', () => {
    const empty = Object.entries(EXEMPT)
      .filter(([, reason]) => reason.trim().length < 30)
      .map(([id]) => id);
    expect(empty).toEqual([]);
  });

  it('does not clear preserved user PREFERENCES', () => {
    // The other half of the contract: over-clearing is a bug too. Theme, locale
    // and view-mode survive logout by design (documented in the module header).
    const source = readFileSync(CLEAR_USER_STATE, 'utf8');
    const removed = [...source.matchAll(/^\s*'([^']+)', \/\//gm)].map((m) => defined(m[1]));
    expect(removed).not.toContain('theme');
    expect(removed).not.toContain('locale');
    expect(removed).not.toContain('galleryViewMode');
  });
});
