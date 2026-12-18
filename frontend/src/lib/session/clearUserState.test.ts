/**
 * Behavioural tests for `$lib/session/clearUserState`.
 *
 * DEFECT THESE CATCH: this module had 0/24 line coverage — no test ever invoked
 * it — which is exactly why `apiCache.clear()` could be absent from the "single
 * source of truth for session cleanup" without anyone noticing. The companion
 * `clearUserState.completeness.test.ts` checks that every stateful module is
 * REGISTERED; these check that a real call actually clears what it claims to and
 * preserves what it claims to.
 *
 * These run the real module against the real stores (no mocks) — cleanup is
 * `Promise.allSettled` and best-effort by design, so a mocked store would let a
 * genuinely-throwing cleanup pass.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { get } from 'svelte/store';
import { clearUserState } from '$lib/session/clearUserState';
import { apiCache, CacheTTL } from '$lib/api/apiCache';
import { capabilities } from '$stores/app/capabilities';
import { peekSectionData, setSectionData } from '$lib/settings/sectionData';
import { loadEffectivePrivacy } from '$stores/privacy/privacyPolicy';
import { currentLiveSession, dispatchLive } from '$stores/live/liveSession';

const privacyApi = vi.hoisted(() => ({ getEffective: vi.fn() }));
vi.mock('$lib/api/privacy', () => ({ PrivacyApi: privacyApi }));

describe('clearUserState', () => {
  beforeEach(() => {
    localStorage.clear();
    apiCache.clear();
  });

  it('empties apiCache, so User B cannot read User A’s cached file list', async () => {
    // apiCache keys are NOT user-scoped ('tags:all', 'files:page:1:...'), and an
    // SPA login does not reload the module holding the Map. Before the
    // registration existed, apiCache.clear() had zero call sites app-wide.
    await apiCache.getOrFetch('tags:all', async () => ['user-a-tag'], CacheTTL.FILES);
    await apiCache.getOrFetch('files:page:1:', async () => ['user-a-file'], CacheTTL.FILES);
    expect(apiCache.stats().size).toBe(2);

    await clearUserState();

    expect(apiCache.stats().size).toBe(0);
  });

  it('forgets the stale-while-revalidate settings copies, so User B never sees User A’s config', async () => {
    setSectionData('settings:auth-config', { local: ['user-a'] });
    setSectionData('settings:pipeline', { steps: [] });

    await clearUserState();

    expect(peekSectionData('settings:auth-config')).toBeUndefined();
    expect(peekSectionData('settings:pipeline')).toBeUndefined();
  });

  it('forgets the cached privacy policy, so User B never reads User A’s organization policy', async () => {
    // Speaker surfaces cache GET /privacy/effective for 15 s per file; the answer is the previous
    // tenant's file owner/organization policy and must not outlive the session (issue #1280).
    privacyApi.getEffective.mockReset();
    privacyApi.getEffective
      .mockResolvedValueOnce({
        organization_uuid: 'org-a',
        voiceprint_matching: { enabled: false },
      })
      .mockResolvedValueOnce({
        organization_uuid: 'org-b',
        voiceprint_matching: { enabled: true },
      });
    expect((await loadEffectivePrivacy('file-1'))?.organization_uuid).toBe('org-a');
    expect((await loadEffectivePrivacy('file-1'))?.organization_uuid).toBe('org-a');
    expect(privacyApi.getEffective).toHaveBeenCalledTimes(1);

    await clearUserState();

    expect((await loadEffectivePrivacy('file-1'))?.organization_uuid).toBe('org-b');
    expect(privacyApi.getEffective).toHaveBeenCalledTimes(2);
  });

  it('resets capabilities to unloaded community defaults (cloud tier leak)', async () => {
    capabilities.set({
      edition: 'cloud',
      loaded: true,
      capabilities: { 'cap:transcription.diarization': false, 'cap:admin.platform': true },
      audience: { 'cap:admin.platform': 'platform' },
      maxUploadBytes: 5_000_000,
    });

    await clearUserState();

    const state = get(capabilities);
    expect(state.capabilities).toEqual({});
    expect(state.audience).toEqual({});
    expect(state.edition).toBe('community');
    // `loaded: false` matters: a consumer that gates on `loaded` must wait for the
    // NEXT user's fetch rather than treat the empty fail-open map as an answer.
    expect(state.loaded).toBe(false);
    // Same tier-scoped leak as above, for the upload ceiling: `undefined` (not the
    // stale 5,000,000) makes $lib/utils/uploadLimits fall back to its coded default
    // until the next user's fetch resolves.
    expect(state.maxUploadBytes).toBeUndefined();
  });

  it('drops a live session in progress, so User B never sees User A’s speaker choices', async () => {
    // The live store holds the transcript, the speaker suggestions and the identity choices the
    // user confirmed but that were not yet written to the saved draft; the controller holds the
    // socket and the microphone. None of it may survive a session change.
    dispatchLive({ type: 'start_requested' });
    dispatchLive({ type: 'identity_confirmed', speaker: 1, profileUuid: 'profile-of-user-a' });
    expect(currentLiveSession().phase).toBe('requesting');
    expect(currentLiveSession().pendingIdentities).toHaveLength(1);

    await clearUserState();

    expect(currentLiveSession().phase).toBe('idle');
    expect(currentLiveSession().pendingIdentities).toEqual([]);
  });

  it('removes the localStorage keys that hold user data', async () => {
    localStorage.setItem('notifications', JSON.stringify([{ id: '1', title: 'User A file done' }]));
    localStorage.setItem('upload_queue', JSON.stringify([{ id: 'u1' }]));
    localStorage.setItem('opentr:uploadPreviousValues', JSON.stringify({ collection: 'Secret' }));

    await clearUserState();

    expect(localStorage.getItem('notifications')).toBeNull();
    expect(localStorage.getItem('upload_queue')).toBeNull();
    expect(localStorage.getItem('opentr:uploadPreviousValues')).toBeNull();
  });

  it('ends an active support-access session on logout and forgets the tab-scoped pointer', async () => {
    // A grant must not outlive the login that started it (issue #1122): the header
    // would otherwise ride the NEXT user's requests in this tab.
    const { supportSession } = await import('$stores/supportAccess/supportSession');
    const { getSupportAccessHeaders, setActiveSupportGrant } = await import(
      '$lib/supportAccess/headers'
    );
    const end = vi.spyOn(supportSession, 'end');
    setActiveSupportGrant('11111111-2222-3333-4444-555555555555');
    sessionStorage.setItem('opentr:supportSession', JSON.stringify({ grantUuid: 'x' }));
    try {
      await clearUserState();

      expect(end).toHaveBeenCalledWith('logout');
      expect(sessionStorage.getItem('opentr:supportSession')).toBeNull();
    } finally {
      end.mockRestore();
      setActiveSupportGrant(null);
    }
    expect(getSupportAccessHeaders('/files/x')).toEqual({});
  });

  it('preserves UI preferences — over-clearing is a bug too', async () => {
    // A logout that resets the user's theme and language is a regression, not
    // extra safety. These are explicitly documented as preserved.
    localStorage.setItem('theme', 'dark');
    localStorage.setItem('i18nextLng', 'fr');
    localStorage.setItem('galleryViewMode', 'list');
    localStorage.setItem('uploadManagerPosition', 'bottom-left');

    await clearUserState();

    expect(localStorage.getItem('theme')).toBe('dark');
    expect(localStorage.getItem('i18nextLng')).toBe('fr');
    expect(localStorage.getItem('galleryViewMode')).toBe('list');
    expect(localStorage.getItem('uploadManagerPosition')).toBe('bottom-left');
  });

  it('resolves even when localStorage throws (private browsing / quota)', async () => {
    // The per-key try/catch is load-bearing: a throwing localStorage must not
    // leave the user half-logged-out with a rejected promise.
    //
    // The hook goes on Storage.prototype deliberately. jsdom's `localStorage` is
    // a Proxy whose `set` writes a storage ITEM, so `localStorage.removeItem = fn`
    // stores a key named "removeItem" and never intercepts the call — this test
    // passed for exactly that reason before, proving nothing.
    const hook = vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
      throw new Error('QuotaExceededError (private browsing)');
    });
    try {
      await expect(clearUserState()).resolves.toBeUndefined();
      expect(hook).toHaveBeenCalledWith('notifications');
    } finally {
      hook.mockRestore();
    }
  });
});

describe('clearUserState and the takedown probe cache', () => {
  it('a user switch re-asks whether the new user has takedowns', async () => {
    const { default: axiosInstance } = await import('$lib/axios');
    const { TakedownNoticesApi } = await import('$lib/api/takedownNotices');
    const get = vi.spyOn(axiosInstance, 'get');
    get.mockResolvedValueOnce({
      data: { takedowns: [{}, {}, {}], limit: 1, next_cursor: null },
    } as never);
    TakedownNoticesApi.resetMineCache();
    expect(await TakedownNoticesApi.hasAnyMine()).toBe(true);
    await clearUserState();
    get.mockResolvedValueOnce({ data: { takedowns: [], limit: 1, next_cursor: null } } as never);
    expect(await TakedownNoticesApi.hasAnyMine()).toBe(false);
    expect(get).toHaveBeenCalledTimes(2);
    get.mockRestore();
  });
});
