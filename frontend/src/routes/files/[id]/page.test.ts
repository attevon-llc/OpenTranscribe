/**
 * `files/[id]/+page.svelte` is the file-detail route: it owns the ONLY
 * `GET /files/{id}` call for this page (`fetchFileDetails`, called from
 * `onMount`), and its loading/error/success states are entirely driven by
 * that single request. Real behavior found while reading the component:
 *
 * - `isLoading` starts `true` and gates a `<FileDetailSkeleton />`.
 * - `fetchFileDetails` has ONE catch-all `catch (error)` block. A 404/403 shows a
 *   not-found state (gallery link, no retry); any other failure (5xx, network)
 *   shows the generic `pageErrorMessage` with a retry button. On any failure
 *   `file` is never assigned, so no content can leak, and
 *   the template's `{:else if file}` branch (which renders `FileHeader`,
 *   `TranscriptDisplay`, etc.) never executes.
 * - On success, `file` is assigned from `response.data` and the page's own
 *   `<svelte:head><title>{file?.filename || ...}</title>` updates — that
 *   title element is owned directly by this file, not a child component, so
 *   it is a reliable success signal without needing the ~15 heavy child
 *   components (FileHeader, VideoPlayer, TranscriptDisplay, ...) to fully
 *   render against their own real dependencies. Those children are stubbed
 *   out below (this suite scopes to the page's own fetch/loading/error state
 *   machine, not to every child panel — each of those is/should be tested
 *   independently, per the same rationale `SettingsModal.test.ts` documents
 *   for its own child settings panels).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, waitFor } from '@testing-library/svelte';
import { tick } from 'svelte';

const mockAxios = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  delete: vi.fn(),
}));
vi.mock('$lib/axios', () => ({ default: mockAxios, isRequestCancelled: () => false }));

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);

const mockGetAISuggestions = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/suggestions', () => ({ getAISuggestions: mockGetAISuggestions }));

const mockGetMediaStreamUrl = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/mediaUrl', () => ({
  getMediaStreamUrl: mockGetMediaStreamUrl,
  getCachedUrlInfo: () => null,
  createUrlRefresher: () => ({ stop: vi.fn() }),
  clearMediaUrlCache: vi.fn(),
}));

// Every child panel this route composes is stubbed to a no-op: this suite
// scopes to the page's own fetch/loading/error state machine (see file
// header comment), not to whether each child renders correctly on real data.
function noopComponent() {
  return () => {};
}
vi.mock('$components/player/VideoPlayer.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/player/WaveformPlayer.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/fileDetail/MetadataDisplay.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/fileDetail/AnalyticsSection.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/transcript/TranscriptDisplay.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/fileDetail/FileHeader.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/tags/TagsSection.svelte', () => ({ default: noopComponent() }));
// A spy rather than a no-op: the comment-availability suite below asserts the page mounts it.
// A Svelte 5 component is a function called with (anchor, props), so the calls are the mounts.
const commentSectionStub = vi.hoisted(() => vi.fn());
vi.mock('$components/comments/CommentSection.svelte', () => ({ default: commentSectionStub }));
vi.mock('$components/collections/CollectionsSection.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/reprocess/SelectiveReprocessModal.svelte', () => ({
  default: noopComponent(),
}));
vi.mock('$components/ui/ConfirmationModal.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/summary/SummaryModal.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/transcript/TranscriptViewModal.svelte', () => ({ default: noopComponent() }));
// Issue #748: these now render directly on the page (moved out of TranscriptDisplay).
vi.mock('$components/transcript/TranscriptActionsBar.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/transcript/SpeakerEditorPanel.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/fileDetail/TxtExportOptionsModal.svelte', () => ({
  default: noopComponent(),
}));
// FileActionButtons is deliberately NOT stubbed: it's the component under test
// for the edit-permission gating suite below. It's purely presentational
// (only depends on `$t`, already mocked, and `Spinner`, mocked just below),
// so it's safe to render for real.
vi.mock('$components/fileDetail/RedactionControls.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/fileDetail/RedactionPendingPanel.svelte', () => ({
  default: noopComponent(),
}));
vi.mock('$components/fileDetail/SpeakerProfileConfirmModal.svelte', () => ({
  default: noopComponent(),
}));
vi.mock('$components/ui/Spinner.svelte', () => ({ default: noopComponent() }));
// Not stubbed: it's a pure presentational component (only depends on the
// already-mocked `$t`), and it doubles as the "still loading" DOM signal.

import Page from './+page.svelte';
import FileActionButtons from '$components/fileDetail/FileActionButtons.svelte';
import type { MediaFileDetail } from '$lib/types/media';
import { apiCache, cacheKey, CacheTTL } from '$lib/api/apiCache';

function completeFileResponse(overrides: Record<string, unknown> = {}) {
  return {
    data: {
      uuid: 'file-1',
      filename: 'meeting-notes.mp4',
      status: 'completed',
      transcript_segments: [{ uuid: 'seg-1', start_time: 0, end_time: 1, text: 'hello' }],
      grouped_segments: [],
      speakers: [],
      total_segments: 1,
      total_speaker_segments: 1,
      segment_limit: 500,
      next_segment_cursor: null,
      my_permission: null,
      collections: [],
      ...overrides,
    },
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mockGetAISuggestions.mockResolvedValue(null);
  mockGetMediaStreamUrl.mockResolvedValue('https://example.com/stream.mp4');
  apiCache.invalidate('prefetch:file:');
});

describe('files/[id]/+page — fetch/loading/error state machine', () => {
  it('renders the completed file once the fetch resolves, and titles the tab from it', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/files/file-1') return Promise.resolve(completeFileResponse());
      if (url === '/speakers') return Promise.resolve({ data: [] });
      return Promise.resolve({ data: {} });
    });

    const { container } = render(Page, { props: { data: { id: 'file-1' } } });

    await waitFor(() => {
      expect(document.title).toBe('meeting-notes.mp4');
    });

    // The generic error container and the loading skeleton must both be gone
    // once the success branch is reached.
    expect(container.querySelector('.error-container')).toBeNull();
    expect(container.querySelector('.skeleton-page')).toBeNull();
  });

  it("consumes the gallery's hover prefetch instead of fetching the file a second time", async () => {
    // The gallery warms this key on hover; the page used to ignore it, so hover + click was two
    // identical GET /files/{id}.
    apiCache.set(cacheKey.fileDetail('file-1'), completeFileResponse().data, CacheTTL.FILES);
    mockAxios.get.mockImplementation((url: string) =>
      Promise.resolve(url === '/speakers' ? { data: [] } : { data: {} })
    );

    render(Page, { props: { data: { id: 'file-1' } } });

    await waitFor(() => expect(document.title).toBe('meeting-notes.mp4'));
    expect(mockAxios.get.mock.calls.filter(([url]) => url === '/files/file-1')).toHaveLength(0);
    // Single use: a later reload (reprocess, retry) must reach the server, not a stale entry.
    expect(apiCache.get(cacheKey.fileDetail('file-1'))).toBeNull();
  });

  it('joins a prefetch that is still in flight rather than racing it with a second request', async () => {
    let resolveDetail!: (v: unknown) => void;
    const detail = new Promise((r) => (resolveDetail = r));
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/files/file-1') return detail;
      return Promise.resolve(url === '/speakers' ? { data: [] } : { data: {} });
    });
    // What prefetchFileDetails does on hover.
    void apiCache.getOrFetch(
      cacheKey.fileDetail('file-1'),
      () => mockAxios.get('/files/file-1').then((r: { data: unknown }) => r.data),
      CacheTTL.FILES
    );

    render(Page, { props: { data: { id: 'file-1' } } });
    await tick();
    resolveDetail(completeFileResponse());

    await waitFor(() => expect(document.title).toBe('meeting-notes.mp4'));
    expect(mockAxios.get.mock.calls.filter(([url]) => url === '/files/file-1')).toHaveLength(1);
  });

  it.each([404, 403])(
    'shows a not-found state with a gallery link and no retry button on a %i',
    async (status) => {
      const denied = { response: { status, data: { detail: 'nope' } } };
      mockAxios.get.mockImplementation((url: string) => {
        if (url === '/files/someone-elses-file') return Promise.reject(denied);
        return Promise.resolve({ data: {} });
      });

      const { container } = render(Page, { props: { data: { id: 'someone-elses-file' } } });

      await waitFor(() => {
        expect(container.querySelector('.error-message')?.textContent).toContain(
          'fileDetail.notFoundOrNoAccess'
        );
      });

      // Retrying cannot help, so no retry affordance; the way out is the gallery.
      expect(container.querySelector('.error-container button')).toBeNull();
      expect(container.querySelector('.error-container a[href="/"]')).not.toBeNull();
      expect(container.textContent).not.toContain('fileDetail.failedToLoadFile');
      // No filename, transcript, or any file-derived content ever reached the DOM.
      expect(container.textContent).not.toContain('someone-elses-file');
      expect(document.title).not.toBe('meeting-notes.mp4');
      // Tab title must not stay on the loading placeholder (#1082).
      expect(document.title).toBe('fileDetail.notFoundTitle');
    }
  );

  it.each([500, undefined])(
    'keeps the generic error and retry button for a real failure (status %s)',
    async (status) => {
      const failure = status ? { response: { status } } : new Error('Network Error');
      mockAxios.get.mockImplementation((url: string) => {
        if (url === '/files/file-1') return Promise.reject(failure);
        return Promise.resolve({ data: {} });
      });

      const { container } = render(Page, { props: { data: { id: 'file-1' } } });

      await waitFor(() => {
        expect(container.querySelector('.error-message')?.textContent).toContain(
          'fileDetail.failedToLoadFile'
        );
      });

      expect(container.querySelector('.error-container button')).not.toBeNull();
      expect(container.querySelector('.error-container a[href="/"]')).toBeNull();
    }
  );
});

describe('files/[id]/+page — deferred DOM work is cancelled on destroy', () => {
  afterEach(() => {
    vi.useRealTimers();
    // Un-wrap the `document` spies below so later tests see the real methods.
    vi.restoreAllMocks();
  });

  /**
   * The page defers several DOM callbacks behind `setTimeout` (player init at
   * 200ms, transcript scroll at 300ms, highlight-flash removal at 2000ms). Each
   * one dereferences `document`. If a pending timer survives the component's
   * destroy it runs against a page the user has navigated away from — and in the
   * vitest suite, against a torn-down jsdom, where it surfaced as an intermittent
   * `ReferenceError: document is not defined` unhandled error that failed the run
   * with every test still reporting green.
   *
   * Fake timers are used to hold the clock still, NOT to suppress the callback:
   * the assertion is that after `unmount()` the callbacks are *gone*, proven by
   * advancing well past every delay the page schedules and observing that nothing
   * touched `document`. Without the `onDestroy` cancellation this fails on
   * `document.querySelector('#player')` inside `initializePlayer`.
   */
  it('cancels its pending timers on unmount, so no callback touches document afterwards', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/files/file-1') return Promise.resolve(completeFileResponse());
      if (url === '/speakers') return Promise.resolve({ data: [] });
      return Promise.resolve({ data: {} });
    });

    vi.useFakeTimers();

    const { unmount } = render(Page, { props: { data: { id: 'file-1' } } });

    // Drive the load with microtask flushes only — every mocked response is an
    // already-resolved promise, so no timer advance is needed, which is what
    // leaves the page's own timers pending at unmount.
    for (let i = 0; i < 25; i++) {
      await Promise.resolve();
      await tick();
    }
    expect(document.title).toBe('meeting-notes.mp4');

    // Non-vacuity: the page must actually have scheduled something. No other
    // timer source is active here (no `waitFor`, no real clock), so this count
    // is the page's own.
    expect(vi.getTimerCount()).toBeGreaterThan(0);

    unmount();

    expect(vi.getTimerCount()).toBe(0);

    const querySelector = vi.spyOn(document, 'querySelector');
    const querySelectorAll = vi.spyOn(document, 'querySelectorAll');
    const getElementById = vi.spyOn(document, 'getElementById');
    await vi.advanceTimersByTimeAsync(5000);

    expect(querySelector).not.toHaveBeenCalled();
    expect(querySelectorAll).not.toHaveBeenCalled();
    expect(getElementById).not.toHaveBeenCalled();
  });
});

describe('files/[id]/+page — edit-permission gating', () => {
  it('owner (my_permission: null) sees the reprocess and generate-summary buttons', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/files/file-1') {
        return Promise.resolve(completeFileResponse({ my_permission: null }));
      }
      if (url === '/speakers') return Promise.resolve({ data: [] });
      return Promise.resolve({ data: {} });
    });

    const { container } = render(Page, { props: { data: { id: 'file-1' } } });

    await waitFor(() => {
      expect(document.title).toBe('meeting-notes.mp4');
    });

    expect(container.querySelector('.reprocess-button-header')).not.toBeNull();
    expect(container.querySelector('.generate-summary-btn')).not.toBeNull();
  });

  it('editor (my_permission: "editor") sees the reprocess and generate-summary buttons', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/files/file-1') {
        return Promise.resolve(completeFileResponse({ my_permission: 'editor' }));
      }
      if (url === '/speakers') return Promise.resolve({ data: [] });
      return Promise.resolve({ data: {} });
    });

    const { container } = render(Page, { props: { data: { id: 'file-1' } } });

    await waitFor(() => {
      expect(document.title).toBe('meeting-notes.mp4');
    });

    expect(container.querySelector('.reprocess-button-header')).not.toBeNull();
    expect(container.querySelector('.generate-summary-btn')).not.toBeNull();
  });

  it('viewer (my_permission: "viewer") never sees the reprocess or generate-summary buttons', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/files/file-1') {
        return Promise.resolve(completeFileResponse({ my_permission: 'viewer' }));
      }
      if (url === '/speakers') return Promise.resolve({ data: [] });
      return Promise.resolve({ data: {} });
    });

    const { container } = render(Page, { props: { data: { id: 'file-1' } } });

    // Confirm the page actually loaded (not just that nothing rendered).
    await waitFor(() => {
      expect(document.title).toBe('meeting-notes.mp4');
    });

    expect(container.querySelector('.reprocess-button-header')).toBeNull();
    expect(container.querySelector('.generate-summary-btn')).toBeNull();
  });

  it('pins the sentinel: an absent my_permission field is treated as owner', async () => {
    // FastAPI always emits the key in practice (MediaFileDetail.my_permission
    // defaults to None, not "missing"), so "absent" is indistinguishable on
    // the wire from `null` = owner, and is correctly treated as such.
    const response = completeFileResponse();
    delete (response.data as { my_permission?: string | null }).my_permission;

    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/files/file-1') return Promise.resolve(response);
      if (url === '/speakers') return Promise.resolve({ data: [] });
      return Promise.resolve({ data: {} });
    });

    const { container } = render(Page, { props: { data: { id: 'file-1' } } });

    await waitFor(() => {
      expect(document.title).toBe('meeting-notes.mp4');
    });

    expect(container.querySelector('.reprocess-button-header')).not.toBeNull();
    expect(container.querySelector('.generate-summary-btn')).not.toBeNull();
  });

  it('FileActionButtons with no canEdit prop passed shows neither gated button (pins the default-deny)', () => {
    // Component-level test: the page always computes and passes canEdit
    // explicitly, so this default is unreachable through the page today —
    // it exists as defense-in-depth. This is the one case in this suite that
    // actually differs between old and new code (old default was `true`).
    const { container } = render(FileActionButtons, {
      props: {
        file: {
          uuid: 'file-1',
          filename: 'meeting-notes.mp4',
          status: 'completed',
          transcript_segments: [],
        } as unknown as MediaFileDetail,
      },
    });

    expect(container.querySelector('.reprocess-button-header')).toBeNull();
    expect(container.querySelector('.generate-summary-btn')).toBeNull();
  });
});

describe('files/[id]/+page — the comment form is always available', () => {
  // Comments are the viewer's own annotations, not transcript text, so withholding the
  // transcript must not withhold them. Issue #748 moved CommentSection into the transcript
  // column's branches and left it out of the redaction-pending one: under an enforced
  // redaction policy (an organization's floor, or the user's own setting) every file whose
  // scan had not finished lost its comment form, and a stuck scan lost it for good.
  function mountedFileIds(): string[] {
    return commentSectionStub.mock.calls.map(([, props]) => (props as { fileId: string }).fileId);
  }

  it.each([
    [
      'the transcript is withheld while redaction runs',
      { redaction_pending: true, transcript_segments: [] },
    ],
    ['the transcript is shown', {}],
    ['there is no transcript yet', { status: 'processing', transcript_segments: null }],
  ])('mounts CommentSection for the file when %s', async (_label, overrides) => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/files/file-1') return Promise.resolve(completeFileResponse(overrides));
      if (url === '/speakers') return Promise.resolve({ data: [] });
      return Promise.resolve({ data: {} });
    });

    render(Page, { props: { data: { id: 'file-1' } } });

    await waitFor(() => expect(document.title).toBe('meeting-notes.mp4'));
    await waitFor(() => expect(mountedFileIds()).toEqual(['file-1']));
  });
});

describe('files/[id]/+page — narrow-screen layout (plan F-f)', () => {
  // Below 1024 px the two columns dissolve and the blocks reorder as siblings:
  // header, player (sticky), actions, transcript, panels, comments.
  const BLOCKS = [
    'video-header',
    'player-block',
    'actions-block',
    'transcript-block',
    'panels-block',
    'comments-block',
  ];

  it('renders each block as its own element so the narrow order can address them', async () => {
    const responses: Record<string, unknown> = {
      '/files/file-1': completeFileResponse(),
      '/speakers': { data: [] },
    };
    mockAxios.get.mockImplementation((url: string) =>
      Promise.resolve(responses[url] ?? { data: {} })
    );

    const { container } = render(Page, { props: { data: { id: 'file-1' } } });
    await waitFor(() => expect(document.title).toBe('meeting-notes.mp4'));

    const video = container.querySelector('.video-column');
    const transcript = container.querySelector('.transcript-column');
    const directChildren = (el: Element | null) =>
      Array.from(el?.children ?? []).map((c) => c.classList[0]);
    expect(directChildren(video)).toEqual(
      expect.arrayContaining(['video-header', 'player-block', 'actions-block', 'panels-block'])
    );
    expect(directChildren(transcript)).toEqual(['transcript-block', 'comments-block']);
  });

  it('orders the blocks player, transcript, panels in the narrow media query', async () => {
    const source = (await import('./+page.svelte?raw')).default as string;
    const narrow = source.slice(source.indexOf('@media (max-width: 1024px)'));
    const block = narrow.slice(0, narrow.indexOf('@media (max-width: 768px)'));
    const orderOf = (cls: string) => {
      const rule = new RegExp(`\\.${cls}\\s*\\{([^}]*)\\}`).exec(block);
      return Number(/order:\s*(\d+)/.exec(rule?.[1] ?? '')?.[1]);
    };
    const orders = BLOCKS.map(orderOf);
    expect(orders).toEqual([1, 2, 3, 4, 5, 6]);
    expect(/\.player-block\s*\{[^}]*position:\s*sticky/.test(block)).toBe(true);
    expect(/\.player-block\s*\{[^}]*max-block-size:\s*40vh/.test(block)).toBe(true);
    expect(/\.video-column,\s*\.transcript-column\s*\{[^}]*display:\s*contents/.test(block)).toBe(
      true
    );
  });
});

describe('files/[id]/+page — focus mode (plan F-h)', () => {
  it('lays out the player at 60% and the transcript at 40% and hides the panels', async () => {
    const source = (await import('./+page.svelte?raw')).default as string;
    const rule = (selector: string) =>
      new RegExp(`${selector.replace(/[.]/g, '\\.')}\\s*\\{([^}]*)\\}`).exec(source)?.[1] ?? '';
    expect(rule('.focus-mode .player-block')).toMatch(/flex:\s*6 1 0/);
    expect(rule('.focus-mode .transcript-block')).toMatch(/flex:\s*4 1 0/);
    expect(rule('.focus-mode .comments-block')).toMatch(/display:\s*none/);
  });

  it('hides the file header in focus mode instead of reserving its height twice', async () => {
    const source = (await import('./+page.svelte?raw')).default as string;
    const rule = (selector: string) =>
      new RegExp(`${selector.replace(/[.]/g, '\\.')}\\s*\\{([^}]*)\\}`).exec(source)?.[1] ?? '';
    expect(source).toMatch(
      /\.focus-mode \.video-column > :global\(\.file-header-main\)\s*\{[^}]*display:\s*none/
    );
    expect(rule('.main-content-grid.focus-mode')).not.toMatch(/6rem/);
  });
});

describe('files/[id]/+page — an imported transcript has no media', () => {
  function serve(overrides: Record<string, unknown>) {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/files/file-1') return Promise.resolve(completeFileResponse(overrides));
      if (url.endsWith('/speaker-timeline'))
        return Promise.resolve({ data: { turns: [], speakers: [] } });
      return Promise.resolve(url === '/speakers' ? { data: [] } : { data: {} });
    });
  }

  it('mounts no player, fetches no stream URL and says why', async () => {
    serve({
      source_kind: 'import',
      content_type: 'text/vnd.opentranscribe.imported-transcript',
      import_format: 'SubRip (SRT)',
    });

    const { container } = render(Page, { props: { data: { id: 'file-1' } } });

    await waitFor(() =>
      expect(container.querySelector('[data-testid="imported-transcript-panel"]')).not.toBeNull()
    );
    expect(mockGetMediaStreamUrl).not.toHaveBeenCalled();
    expect(container.querySelector('.reprocess-button-header')).toBeNull();
    expect(container.querySelector('.video-title h4')?.textContent?.trim()).toBe(
      'fileDetail.imported.heading'
    );
  });

  it('still loads the media of an uploaded file (control)', async () => {
    serve({ content_type: 'video/mp4' });

    const { container } = render(Page, { props: { data: { id: 'file-1' } } });

    await waitFor(() => expect(mockGetMediaStreamUrl).toHaveBeenCalled());
    expect(container.querySelector('[data-testid="imported-transcript-panel"]')).toBeNull();
  });
});
