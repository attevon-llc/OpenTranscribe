/**
 * `FilterSidebar.svelte` owns the gallery's faceted-filter state and turns it
 * into a `filter` custom event carrying a plain object (`{ search, tags,
 * speaker, collectionId, language, dates, durationRange,
 * fileTypes, statuses, ownership }`) — the PARENT route is what serializes
 * that into URL params (`+page.svelte`), not this component. So "emits both
 * in the resulting query/URL params" is tested here as "the dispatched
 * `filter` event's `tags` array contains both selections" — this component's
 * actual contract with its consumer.
 *
 * Confirmed by reading the component: tag/speaker/file-type/status selection
 * is immediate (`triggerFiltersImmediate`), not debounced — only the free-text
 * search box and the two range sliders go through the 400ms debounce. `reset`
 * clears every piece of local state AND dispatches a `reset` event.
 *
 * Zero-result facets: `allTags.slice(0, 6)` is rendered unconditionally by
 * whatever `/tags` returns — there is no `usage_count > 0` filter anywhere in
 * this component, so a tag with `usage_count: 0` renders exactly like any
 * other (this is the actual behavior — the task description's "greyed out"
 * assumption does not hold; it is not disabled or styled differently, it is
 * simply not excluded from the list).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

// The key stands in for the copy, but interpolated values are appended: a
// message whose whole job is to report a number ("showing the first 200") is
// only testable if the number survives the stub.
const currentLocale = vi.hoisted(() => ({ code: 'en' }));
vi.mock('$stores/locale', () => ({
  locale: {
    subscribe: (run: (value: string) => void) => {
      run(currentLocale.code);
      return () => {};
    },
  },
  t: {
    subscribe: (run: (value: (key: string, vars?: Record<string, unknown>) => string) => void) => {
      run((key: string, vars?: Record<string, unknown>) =>
        vars ? `${key} ${Object.values(vars).join(' ')}` : key
      );
      return () => {};
    },
  },
}));

vi.mock('$lib/i18n', () => ({ translateSpeakerLabel: (name: string) => name }));

const mockListTags = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/tags', () => ({ listTags: mockListTags }));

const mockAxios = vi.hoisted(() => ({ get: vi.fn() }));
// The real `$lib/axios` around the mock client, and no cache: see $testMocks/apiModuleMocks.
vi.mock('$lib/axios', async (importOriginal) =>
  (await import('$testMocks/apiModuleMocks')).axiosModuleWith(importOriginal, mockAxios)
);
vi.mock('$lib/api/apiCache', async () =>
  (await import('$testMocks/apiModuleMocks')).passThroughApiCache(
    ['tags', 'speakers', 'metadataFilters', 'owners'],
    ['TAGS', 'SPEAKERS', 'METADATA', 'OWNERS']
  )
);

// Heavy third-party widgets not under test here — stub to keep the DOM small
// and avoid unrelated jsdom incompatibilities.
//
// The slider stub RECORDS the props it was constructed with, because #744's
// bug is entirely about what `min`/`max` the control is given and *when*: a
// slider handed the hardcoded 0–3600 seed instead of the library's real bounds
// produces a range that matches every file, which is what "moving the slider
// does not filter" looked like.
const sliderMounts = vi.hoisted(() => [] as unknown[][]);
vi.mock('svelte-range-slider-pips', () => ({
  default: function RangeSliderStub(this: unknown, ...args: unknown[]) {
    sliderMounts.push(args);
    return { $set: () => {}, $destroy: () => {} };
  },
}));

/** The props a recorded slider construction was given, whatever call shape Svelte used. */
function sliderProps(index: number): Record<string, unknown> {
  const args = sliderMounts[index] ?? [];
  for (const arg of args) {
    if (arg && typeof arg === 'object') {
      const candidate = arg as Record<string, unknown>;
      if (candidate.props && typeof candidate.props === 'object') {
        return candidate.props as Record<string, unknown>;
      }
      if ('min' in candidate && 'max' in candidate) return candidate;
    }
  }
  throw new Error(`no slider props recorded at ${index}: ${JSON.stringify(args)}`);
}
vi.mock('@svelte-plugins/datepicker', () => ({
  DatePicker: () => ({ $set: () => {}, $destroy: () => {} }),
}));
vi.mock('$components/collections/CollectionsFilter.svelte', () => ({
  default: () => ({ $set: () => {}, $destroy: () => {} }),
}));

// Svelte 5 removed `component.$on(...)`, so dispatched events are only
// observable through an `on:event` listener in a consumer's markup.
import FilterSidebarTestHost from './FilterSidebarTestHost.svelte';
import FilterSidebarHiddenOwnersHost from './FilterSidebarHiddenOwnersHost.svelte';

function tag(name: string, usage_count = 5) {
  return { uuid: `tag-${name}`, name, usage_count };
}

function speaker(label: string, { unnamed = false, count = 1 } = {}) {
  return {
    uuid: `spk-${label}`,
    name: unnamed ? label : 'SPEAKER_00',
    display_name: unnamed ? null : label,
    media_count: count,
    is_unnamed: unnamed,
  };
}

const METADATA = {
  duration: { min: 0, max: 100 },
  file_size: { min: 0, max: 100 },
  languages: [],
};

function owner(uuid: string, full_name: string | null, masked_email = 'ow***@example.com') {
  return { uuid, full_name, masked_email };
}

beforeEach(() => {
  vi.clearAllMocks();
  sliderMounts.length = 0;
  mockListTags.mockResolvedValue([tag('urgent', 3), tag('empty-tag', 0)]);
  mockAxios.get.mockImplementation((url: string) => {
    if (url === '/speakers') return Promise.resolve({ data: [] });
    if (url === '/files/metadata-filters') return Promise.resolve({ data: METADATA });
    if (url === '/files/owners') return Promise.resolve({ data: [] });
    return Promise.resolve({ data: {} });
  });
});

/**
 * Issue #743 — the roster only ever contained speakers a HUMAN had renamed, so
 * a freshly-diarized library filtered by nothing at all. The sidebar now opts
 * in to unlabeled speakers and, because a `SPEAKER_nn` placeholder is scoped to
 * one file and is not a person, collapses them into a single
 * "files with unlabeled speakers" facet instead of listing them as people.
 */
describe('FilterSidebar — unlabeled speakers (#743)', () => {
  it('asks the API for unlabeled speakers as well as named ones', async () => {
    render(FilterSidebarTestHost);

    await waitFor(() => expect(mockAxios.get).toHaveBeenCalledWith('/speakers', expect.anything()));
    const [, config] = mockAxios.get.mock.calls.find(([url]) => url === '/speakers')!;
    expect(config.params.include_unnamed).toBe(true);
    // One more than the page size — the over-full page IS the truncation signal.
    expect(config.params.limit).toBe(201);
  });

  it('never renders an unlabeled placeholder as a person', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') {
        return Promise.resolve({
          data: [speaker('Priya Patel'), speaker('SPEAKER_00', { unnamed: true, count: 4 })],
        });
      }
      if (url === '/files/metadata-filters') return Promise.resolve({ data: METADATA });
      return Promise.resolve({ data: {} });
    });

    const { container } = render(FilterSidebarTestHost);
    // The person, and the aggregate facet — never a button per placeholder.
    await waitFor(() => expect(container.querySelectorAll('.speaker-button').length).toBe(2));

    const labels = Array.from(container.querySelectorAll('.speaker-button')).map(
      (el) => el.textContent?.trim()
    );
    expect(labels.some((l) => l?.startsWith('Priya Patel'))).toBe(true);
    expect(labels.some((l) => l?.includes('SPEAKER_00'))).toBe(false);
    expect(container.querySelector('[data-testid="unlabeled-speakers-facet"]')).not.toBeNull();
  });

  it('offers one aggregate facet that selects every unlabeled placeholder at once', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') {
        return Promise.resolve({
          data: [
            speaker('SPEAKER_00', { unnamed: true }),
            speaker('SPEAKER_01', { unnamed: true }),
          ],
        });
      }
      if (url === '/files/metadata-filters') return Promise.resolve({ data: METADATA });
      return Promise.resolve({ data: {} });
    });

    const events: Array<{ speaker: string[] }> = [];
    const { container } = render(FilterSidebarTestHost, {
      props: { onFilter: (detail: unknown) => events.push(detail as { speaker: string[] }) },
    });
    const facet = (await waitFor(() => {
      const el = container.querySelector('[data-testid="unlabeled-speakers-facet"]');
      expect(el).not.toBeNull();
      return el;
    })) as HTMLElement;

    await fireEvent.click(facet);

    expect(events[events.length - 1].speaker).toEqual(['SPEAKER_00', 'SPEAKER_01']);
  });
});

/**
 * Issue #743(a) — the catch set `allSpeakers = []`, so a 500 rendered exactly
 * like "you have no named speakers": no error, no retry, no way to tell the
 * filter was broken rather than empty.
 */
describe('FilterSidebar — speaker fetch failures are visible (#743a)', () => {
  it('shows an error with a retry instead of an empty roster', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') return Promise.reject(new Error('boom'));
      if (url === '/files/metadata-filters') return Promise.resolve({ data: METADATA });
      return Promise.resolve({ data: {} });
    });

    const { container } = render(FilterSidebarTestHost);

    await waitFor(() =>
      expect(container.querySelector('[data-testid="speakers-retry"]')).not.toBeNull()
    );
    expect(container.textContent).not.toContain('filter.noSpeakersDetected');
  });

  it('retry re-requests and recovers', async () => {
    let fail = true;
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') {
        return fail
          ? Promise.reject(new Error('boom'))
          : Promise.resolve({ data: [speaker('Priya Patel')] });
      }
      if (url === '/files/metadata-filters') return Promise.resolve({ data: METADATA });
      return Promise.resolve({ data: {} });
    });

    const { container } = render(FilterSidebarTestHost);
    const retry = (await waitFor(() => {
      const el = container.querySelector('[data-testid="speakers-retry"]');
      expect(el).not.toBeNull();
      return el;
    })) as HTMLElement;

    fail = false;
    await fireEvent.click(retry);

    await waitFor(() => expect(container.querySelectorAll('.speaker-button').length).toBe(1));
  });
});

/**
 * The speakers section showed "could not load speakers" while every `/speakers` call the
 * backend saw returned 200. Loads overlap (mount, push invalidation, search) and settle in
 * either order, and only the newest may decide what the section shows; a request cancelled at
 * sign-out is not a failure either.
 */
describe('FilterSidebar — only the newest speaker load decides the section', () => {
  type Pending = { resolve: (v: unknown) => void; reject: (e: unknown) => void };

  function holdSpeakerRequests(): Pending[] {
    const pending: Pending[] = [];
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') {
        return new Promise((resolve, reject) => pending.push({ resolve, reject }));
      }
      if (url === '/files/metadata-filters') return Promise.resolve({ data: METADATA });
      return Promise.resolve({ data: [] });
    });
    return pending;
  }

  function invalidateSpeakers() {
    window.dispatchEvent(new CustomEvent('cache-invalidated', { detail: { scope: 'speakers' } }));
  }

  it('an older load failing after a newer one succeeded does not replace the list with an error', async () => {
    const pending = holdSpeakerRequests();
    const { container } = render(FilterSidebarTestHost);
    await waitFor(() => expect(pending).toHaveLength(1));
    invalidateSpeakers();
    await waitFor(() => expect(pending).toHaveLength(2));

    pending[1]!.resolve({ data: [speaker('Priya Patel')] });
    await waitFor(() => expect(container.querySelectorAll('.speaker-button').length).toBe(1));
    pending[0]!.reject(new Error('Network Error'));
    await new Promise((r) => setTimeout(r, 0));

    expect(container.querySelector('[data-testid="speakers-retry"]')).toBeNull();
    expect(container.querySelectorAll('.speaker-button').length).toBe(1);
  });

  it('an older load succeeding last does not overwrite the newer list', async () => {
    const pending = holdSpeakerRequests();
    const { container } = render(FilterSidebarTestHost);
    await waitFor(() => expect(pending).toHaveLength(1));
    invalidateSpeakers();
    await waitFor(() => expect(pending).toHaveLength(2));

    pending[1]!.resolve({ data: [speaker('New Name')] });
    await waitFor(() => expect(container.textContent).toContain('New Name'));
    pending[0]!.resolve({ data: [speaker('Stale Name')] });
    await new Promise((r) => setTimeout(r, 0));

    expect(container.textContent).toContain('New Name');
    expect(container.textContent).not.toContain('Stale Name');
  });

  it('a request cancelled at sign-out shows no error state', async () => {
    const pending = holdSpeakerRequests();
    const { container } = render(FilterSidebarTestHost);
    await waitFor(() => expect(pending).toHaveLength(1));
    pending[0]!.reject(
      Object.assign(new Error('canceled'), { code: 'ERR_CANCELED', name: 'CanceledError' })
    );
    await waitFor(() => expect(container.textContent).not.toContain('filter.loadingSpeakers'));
    expect(container.querySelector('[data-testid="speakers-retry"]')).toBeNull();
  });

  it('a real failure of the newest load still shows the error and retry', async () => {
    const pending = holdSpeakerRequests();
    const { container } = render(FilterSidebarTestHost);
    await waitFor(() => expect(pending).toHaveLength(1));
    pending[0]!.reject(new Error('Network Error'));
    await waitFor(() =>
      expect(container.querySelector('[data-testid="speakers-retry"]')).not.toBeNull()
    );
  });
});

/**
 * Issue #743(b) — the roster is capped server-side and the sidebar neither
 * asked for a page size nor said the list had been cut, so at scale speakers
 * were simply missing with nothing on screen to say so.
 */
describe('FilterSidebar — roster truncation is signalled (#743b)', () => {
  it('flags truncation when the server has more speakers than one page', async () => {
    // One more row than the page size is exactly how truncation is detected —
    // an over-full page is the only answer that distinguishes "capped" from
    // "this is all of them".
    const overfull = Array.from({ length: 201 }, (_, i) => speaker(`Person ${i}`));
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') return Promise.resolve({ data: overfull });
      if (url === '/files/metadata-filters') return Promise.resolve({ data: METADATA });
      return Promise.resolve({ data: {} });
    });

    const { container } = render(FilterSidebarTestHost);

    const notice = (await waitFor(() => {
      const el = container.querySelector('[data-testid="speakers-truncated"]');
      expect(el).not.toBeNull();
      return el;
    })) as HTMLElement;

    // It must name how many are being shown, not just say "some are missing".
    expect(notice.textContent).toContain('200');
  });

  it('says nothing about truncation for a roster that fits', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') return Promise.resolve({ data: [speaker('Priya Patel')] });
      if (url === '/files/metadata-filters') return Promise.resolve({ data: METADATA });
      return Promise.resolve({ data: {} });
    });

    const { container } = render(FilterSidebarTestHost);
    await waitFor(() => expect(container.querySelectorAll('.speaker-button').length).toBe(1));

    expect(container.querySelector('[data-testid="speakers-truncated"]')).toBeNull();
  });
});

/**
 * Issue #744 — the duration control did not filter. The wiring was fine; the
 * BOUNDS were not. `durationBounds` is seeded `{min: 0, max: 3600}` and only
 * corrected from `/files/metadata-filters`, and the slider was rendered (and
 * draggable) before that answered — and kept rendering against the fabricated
 * seed when the request FAILED, because the catch just set `metadataLoaded`
 * and carried on. Dragging inside a 0–3600 range on a library of 100-second
 * files produces a range every file satisfies, so nothing appears to happen.
 *
 * The `at-bound → null` collapse is correct and is left alone; what is fixed
 * is ever showing a control whose bounds are made up.
 */
describe('FilterSidebar — duration slider handle names', () => {
  // axe `aria-input-field-name`: each handle is a role="slider" and needs its own name
  // (WCAG 2.2 SC 4.1.2; the APG multi-thumb slider pattern labels each thumb).
  it('names the minimum and the maximum handle, in handle order', async () => {
    render(FilterSidebarTestHost);
    await waitFor(() => expect(sliderMounts.length).toBeGreaterThan(0));
    expect(sliderProps(0).ariaLabels).toEqual(['filter.durationMin', 'filter.durationMax']);
  });
});

describe('FilterSidebar — duration slider direction (UI-pass R5)', () => {
  it.each([
    ['en', false],
    ['ar', true],
  ])('locale %s gives the slider reversed=%s', async (code, expected) => {
    currentLocale.code = code;
    try {
      render(FilterSidebarTestHost);
      await waitFor(() => expect(sliderMounts.length).toBeGreaterThan(0));
      expect(sliderProps(sliderMounts.length - 1).reversed).toBe(expected);
    } finally {
      currentLocale.code = 'en';
    }
  });
});

describe('FilterSidebar — duration slider bounds (#744)', () => {
  it('does not render the sliders until the real bounds have arrived', async () => {
    let resolveMetadata: (value: unknown) => void = () => {};
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') return Promise.resolve({ data: [] });
      if (url === '/files/metadata-filters') {
        return new Promise((resolve) => {
          resolveMetadata = resolve;
        });
      }
      return Promise.resolve({ data: {} });
    });

    const { container } = render(FilterSidebarTestHost);
    await waitFor(() => expect(container.querySelectorAll('.tag-button').length).toBe(2));

    expect(sliderMounts).toHaveLength(0);

    resolveMetadata({ data: METADATA });
    await waitFor(() => expect(sliderMounts.length).toBeGreaterThan(0));
  });

  it('gives the duration slider the library bounds, never the hardcoded seed', async () => {
    render(FilterSidebarTestHost);

    await waitFor(() => expect(sliderMounts.length).toBeGreaterThan(0));
    const duration = sliderProps(0);
    expect(duration.min).toBe(0);
    expect(duration.max).toBe(100);
  });

  it('surfaces a retry instead of fabricated 0–3600 bounds when metadata fails', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') return Promise.resolve({ data: [] });
      if (url === '/files/metadata-filters') return Promise.reject(new Error('boom'));
      return Promise.resolve({ data: {} });
    });

    const { container } = render(FilterSidebarTestHost);

    await waitFor(() =>
      expect(container.querySelector('[data-testid="metadata-retry"]')).not.toBeNull()
    );
    expect(sliderMounts).toHaveLength(0);
  });
});

/**
 * Issue #750 item 8 — duration quick chips. They must share the slider's
 * exact null-at-bounds conversion (so a chip click and a slider drag never
 * disagree about what's filtered — trap 1 in the plan), and a chip that
 * provably cannot match anything in this library must not render at all
 * (the same class of defect #744 fixed for the sliders themselves).
 */
describe('FilterSidebar — duration quick chips (#750)', () => {
  it('only renders chips that can match something in this library', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') return Promise.resolve({ data: [] });
      // A 100-second library: only the "1-10 min" chip (60-600s) overlaps.
      if (url === '/files/metadata-filters') {
        return Promise.resolve({
          data: { duration: { min: 0, max: 100 }, file_size: { min: 0, max: 100 }, languages: [] },
        });
      }
      return Promise.resolve({ data: {} });
    });

    const { container } = render(FilterSidebarTestHost);
    await waitFor(() =>
      expect(container.querySelectorAll('.duration-chip-list button').length).toBeGreaterThan(0)
    );

    const chips = Array.from(
      container.querySelectorAll('.duration-chip-list button')
    ) as HTMLElement[];
    expect(chips).toHaveLength(1);
    expect(chips[0].textContent).toContain('filter.duration1to10');
  });

  it('clicking a chip dispatches the same null-at-bounds range the slider would', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') return Promise.resolve({ data: [] });
      // Wide bounds so every chip renders and none of them sit at a bound.
      if (url === '/files/metadata-filters') {
        return Promise.resolve({
          data: { duration: { min: 0, max: 4000 }, file_size: { min: 0, max: 100 }, languages: [] },
        });
      }
      return Promise.resolve({ data: {} });
    });

    const events: Array<{ durationRange: { min: number | null; max: number | null } }> = [];
    const { container } = render(FilterSidebarTestHost, {
      props: {
        onFilter: (detail: unknown) =>
          events.push(detail as { durationRange: { min: number | null; max: number | null } }),
      },
    });
    await waitFor(() =>
      expect(container.querySelectorAll('.duration-chip-list button').length).toBe(4)
    );

    const chips = Array.from(
      container.querySelectorAll('.duration-chip-list button')
    ) as HTMLElement[];
    // "11-30 min" -> [660, 1800] seconds, neither end at the 0-4000 bounds.
    await fireEvent.click(chips[1]);

    const last = events[events.length - 1];
    expect(last.durationRange).toEqual({ min: 660, max: 1800 });
  });

  it('a chip touching the library max collapses that end to null, like the slider', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') return Promise.resolve({ data: [] });
      // Library maxes out at 1800s — the "11-30 min" chip's upper end (1800)
      // sits exactly on the bound, so the effective max must be null.
      if (url === '/files/metadata-filters') {
        return Promise.resolve({
          data: { duration: { min: 0, max: 1800 }, file_size: { min: 0, max: 100 }, languages: [] },
        });
      }
      return Promise.resolve({ data: {} });
    });

    const events: Array<{ durationRange: { min: number | null; max: number | null } }> = [];
    const { container } = render(FilterSidebarTestHost, {
      props: {
        onFilter: (detail: unknown) =>
          events.push(detail as { durationRange: { min: number | null; max: number | null } }),
      },
    });
    await waitFor(() =>
      expect(container.querySelectorAll('.duration-chip-list button').length).toBe(2)
    );

    const chips = Array.from(
      container.querySelectorAll('.duration-chip-list button')
    ) as HTMLElement[];
    await fireEvent.click(chips[1]); // "11-30 min"

    const last = events[events.length - 1];
    expect(last.durationRange).toEqual({ min: 660, max: null });
  });
});

describe('FilterSidebar — facet selection', () => {
  it('selecting two tag facets includes both in the dispatched filter event', async () => {
    const events: unknown[] = [];
    const { container } = render(FilterSidebarTestHost, {
      props: { onFilter: (detail: unknown) => events.push(detail) },
    });
    await waitFor(() => expect(container.querySelectorAll('.tag-button').length).toBe(2));

    const buttons = Array.from(container.querySelectorAll('.tag-button')) as HTMLElement[];
    await fireEvent.click(buttons[0]); // urgent
    await fireEvent.click(buttons[1]); // empty-tag

    const last = events[events.length - 1] as { tags: string[] };
    expect(last.tags).toEqual(['urgent', 'empty-tag']);
  });

  it('a zero-usage-count tag still renders in the facet list (not excluded)', async () => {
    const { container } = render(FilterSidebarTestHost);
    await waitFor(() => expect(container.querySelectorAll('.tag-button').length).toBe(2));

    const labels = Array.from(container.querySelectorAll('.tag-button')).map(
      (el) => el.textContent?.trim()
    );
    expect(labels.some((l) => l?.startsWith('empty-tag'))).toBe(true);
  });
});

/**
 * Issue #966 — the gallery's ownership facet gained a searchable multi-select
 * of specific owners. `GET /files/owners` is a CLOSED enumeration (no `q`
 * parameter), so these tests pin the component's half of that contract: it
 * requests the list with no query, renders exactly what the server returned,
 * and never invents its own free-text filter request against that endpoint.
 */
describe('FilterSidebar — owner filter (issue #966)', () => {
  function ownerSection(container: HTMLElement): HTMLElement {
    const heading = Array.from(container.querySelectorAll('h3')).find(
      (h) => h.textContent?.trim() === 'filter.ownership'
    );
    if (!heading) throw new Error('owners filter-section heading not found');
    const section = heading.closest('.filter-section');
    if (!section) throw new Error('owners filter-section not found');
    return section as HTMLElement;
  }

  it('fetches the owner list with no free-text query parameter', async () => {
    mockAxios.get.mockImplementation((url: string, config?: { params?: unknown }) => {
      if (url === '/speakers') return Promise.resolve({ data: [] });
      if (url === '/files/metadata-filters') return Promise.resolve({ data: METADATA });
      if (url === '/files/owners') {
        // Constraint 2 of #966's security review: no q/search param, ever.
        expect(config?.params).toBeUndefined();
        return Promise.resolve({ data: [owner('u1', 'Alice')] });
      }
      return Promise.resolve({ data: {} });
    });

    const { container } = render(FilterSidebarTestHost);
    const section = ownerSection(container);
    await waitFor(() => expect(section.querySelector('.multiselect-toggle')).toBeTruthy());
    await fireEvent.click(section.querySelector('.multiselect-toggle') as HTMLElement);
    // The options panel is portaled to <body> (anchoredPanel), so it is not inside the section.
    await waitFor(() => expect(document.body.textContent).toContain('Alice'));
  });

  it('selecting an owner includes their uuid in the dispatched filter event', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') return Promise.resolve({ data: [] });
      if (url === '/files/metadata-filters') return Promise.resolve({ data: METADATA });
      if (url === '/files/owners') {
        return Promise.resolve({ data: [owner('u1', 'Alice'), owner('u2', null, 'bo***@x.com')] });
      }
      return Promise.resolve({ data: {} });
    });

    const events: unknown[] = [];
    const { container } = render(FilterSidebarTestHost, {
      props: { onFilter: (detail: unknown) => events.push(detail) },
    });

    const section = ownerSection(container);
    await waitFor(() => expect(section.querySelector('.multiselect-toggle')).toBeTruthy());
    await fireEvent.click(section.querySelector('.multiselect-toggle') as HTMLElement);

    await waitFor(() => expect(document.querySelectorAll('.option-item').length).toBe(2));
    const options = Array.from(document.querySelectorAll('.option-item')) as HTMLElement[];
    // A masked-email-only owner (no full_name) must still render as a legible
    // option — falls back to `masked_email`, never a raw address.
    expect(options.map((o) => o.textContent?.trim())).toEqual(
      expect.arrayContaining([
        expect.stringContaining('Alice'),
        expect.stringContaining('bo***@x.com'),
      ])
    );

    const aliceCheckbox = options
      .find((o) => o.textContent?.includes('Alice'))
      ?.querySelector('input[type="checkbox"]') as HTMLInputElement;
    await fireEvent.click(aliceCheckbox);

    const last = events[events.length - 1] as { owners: string[] };
    expect(last.owners).toEqual(['u1']);
  });

  it('a failed owner fetch shows a retry instead of an empty, indistinguishable list', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') return Promise.resolve({ data: [] });
      if (url === '/files/metadata-filters') return Promise.resolve({ data: METADATA });
      if (url === '/files/owners') return Promise.reject(new Error('boom'));
      return Promise.resolve({ data: {} });
    });

    const { container } = render(FilterSidebarTestHost);
    await waitFor(() =>
      expect(ownerSection(container).querySelector('[data-testid="owners-retry"]')).not.toBeNull()
    );
    expect(container.textContent).not.toContain('filter.noOwners');
  });

  it('resetting filters clears the selected owners', async () => {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') return Promise.resolve({ data: [] });
      if (url === '/files/metadata-filters') return Promise.resolve({ data: METADATA });
      if (url === '/files/owners') return Promise.resolve({ data: [owner('u1', 'Alice')] });
      return Promise.resolve({ data: {} });
    });

    const { container } = render(FilterSidebarTestHost);

    const section = ownerSection(container);
    const toggle = () => section.querySelector('.multiselect-toggle') as HTMLElement;
    await waitFor(() => expect(toggle()).toBeTruthy());
    await fireEvent.click(toggle());
    await waitFor(() => expect(document.querySelectorAll('.option-item').length).toBe(1));
    let checkbox = document.querySelector(
      '.options-list input[type="checkbox"]'
    ) as HTMLInputElement;
    await fireEvent.click(checkbox);
    await waitFor(() => expect(checkbox.checked).toBe(true));

    const resetBtn = container.querySelector('.reset-button') as HTMLElement;
    await fireEvent.click(resetBtn);

    // Clicking the reset button (outside the multiselect) closes its
    // dropdown via its own click-outside handler, so re-open it and read the
    // checkbox fresh — it reactively reflects the parent's now-empty
    // `selectedOwners`, the same source-of-truth pattern the tag reset test
    // above pins via `.tag-button.selected`.
    await fireEvent.click(toggle());
    await waitFor(() => {
      checkbox = document.querySelector('.options-list input[type="checkbox"]') as HTMLInputElement;
      expect(checkbox.checked).toBe(false);
    });
  });
});

describe('FilterSidebar — reset', () => {
  it('clearing all filters deselects every facet and dispatches reset', async () => {
    let resetFired = false;
    const { container } = render(FilterSidebarTestHost, {
      props: { onReset: () => (resetFired = true) },
    });
    await waitFor(() => expect(container.querySelectorAll('.tag-button').length).toBe(2));

    const buttons = Array.from(container.querySelectorAll('.tag-button')) as HTMLElement[];
    await fireEvent.click(buttons[0]);
    expect(buttons[0].classList.contains('selected')).toBe(true);

    const resetBtn = container.querySelector('.reset-button') as HTMLElement;
    await fireEvent.click(resetBtn);

    expect(resetFired).toBe(true);
    // Source of truth is the button's reactive `selected` class, driven by
    // the component's own `selectedTags` array.
    await waitFor(() => expect(buttons[0].classList.contains('selected')).toBe(false));
  });
});

/**
 * Package A of the UX designer review (#750 items 26, 29, 30): section order
 * follows the list columns, the file-size filter is gone from the UI, and
 * ownership is ONE section holding both the Mine/Shared chips and the owner
 * dropdown.
 */
describe('FilterSidebar — designer-review layout (#750)', () => {
  const sectionHeadings = (container: HTMLElement) =>
    Array.from(container.querySelectorAll('.filter-section h3')).map((h) => h.textContent?.trim());

  async function renderLoaded(languages: string[] = []) {
    mockAxios.get.mockImplementation((url: string) => {
      if (url === '/speakers') return Promise.resolve({ data: [] });
      if (url === '/files/metadata-filters')
        return Promise.resolve({ data: { ...METADATA, languages } });
      if (url === '/files/owners') return Promise.resolve({ data: [owner('u1', 'Alice')] });
      return Promise.resolve({ data: {} });
    });
    const events: unknown[] = [];
    const utils = render(FilterSidebarTestHost, {
      props: { onFilter: (detail: unknown) => events.push(detail) },
    });
    await waitFor(() => expect(utils.container.querySelector('.duration-chip-list')).toBeTruthy());
    await waitFor(() =>
      expect(utils.container.querySelector('.multiselect-container')).toBeTruthy()
    );
    return { ...utils, events };
  }

  it('renders sections in the decided order', async () => {
    const { container } = await renderLoaded(['en', 'es']);
    expect(sectionHeadings(container)).toEqual([
      'filter.fileType',
      'common.speakers',
      'common.duration',
      'filter.dateRange',
      'filter.processingStatus',
      'filter.tags',
      'filter.collections',
      'filter.language',
      'filter.ownership',
    ]);
  });

  it('omits the language section for a single-language library', async () => {
    const { container } = await renderLoaded(['en']);
    expect(sectionHeadings(container)).not.toContain('filter.language');
    expect(sectionHeadings(container).at(-1)).toBe('filter.ownership');
  });

  it('has no file-size section, slider or retry control', async () => {
    const { container } = await renderLoaded();
    expect(sectionHeadings(container)).not.toContain('filter.fileSize');
    expect(container.querySelector('[data-testid="filesize-metadata-retry"]')).toBeNull();
  });

  it('emits no fileSizeRange from a chip click, a facet click or reset', async () => {
    const { container, events } = await renderLoaded();
    await fireEvent.click(container.querySelector('.duration-chip-list button') as HTMLElement);
    await fireEvent.click(container.querySelector('.file-type-button') as HTMLElement);
    await fireEvent.click(container.querySelector('.reset-button') as HTMLElement);
    expect(events.length).toBeGreaterThan(0);
    for (const detail of events) {
      expect(detail).not.toHaveProperty('fileSizeRange');
    }
  });

  it('ownership is one section holding the chips and the owners dropdown', async () => {
    const { container } = await renderLoaded();
    const headings = Array.from(container.querySelectorAll('.filter-section h3')).filter(
      (h) => h.textContent?.trim() === 'filter.ownership'
    );
    expect(headings).toHaveLength(1);
    expect(sectionHeadings(container)).not.toContain('filter.owners');
    const section = headings[0].closest('.filter-section') as HTMLElement;
    expect(section.querySelectorAll('.ownership-button')).toHaveLength(3);
    expect(section.querySelector('.multiselect-container')).not.toBeNull();
  });

  it('keeps the Mine/Shared chips when the owner dropdown is hidden', async () => {
    const { container } = render(FilterSidebarHiddenOwnersHost);
    await waitFor(() => expect(container.querySelectorAll('.ownership-button')).toHaveLength(3));
    const section = container.querySelector('.ownership-button')?.closest('.filter-section');
    expect(section?.querySelector('.multiselect-container')).toBeNull();
  });
});
