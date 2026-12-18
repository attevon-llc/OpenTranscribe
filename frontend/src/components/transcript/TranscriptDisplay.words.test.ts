/**
 * Word timings load (plan F-a): once per file view with `include=words`, again when the reader
 * flips to the original transcript, never while "Highlight words" is off, and a failure leaves the
 * transcript as it was.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { tick } from 'svelte';

const axiosGet = vi.hoisted(() => vi.fn());
vi.mock('$lib/axios', () => ({ default: { get: axiosGet }, isRequestCancelled: () => false }));

import TranscriptDisplay from './TranscriptDisplay.svelte';
import { StubIntersectionObserver, oneSegmentFile } from '$testMocks/transcriptDisplayFixtures';
import { highlightWords, showUncertainWords } from '$lib/fileDetail/transcriptPrefs';

const file = oneSegmentFile;

const wordRequests = () => axiosGet.mock.calls.filter(([url]) => String(url).endsWith('/segments'));

async function settle() {
  await tick();
  await Promise.resolve();
  await tick();
}

beforeEach(() => {
  vi.stubGlobal('IntersectionObserver', StubIntersectionObserver);
  axiosGet.mockReset();
  axiosGet.mockResolvedValue({ data: { total: 0, total_segments: 0, transcript_segments: [] } });
  highlightWords.set(true);
});

afterEach(() => {
  vi.unstubAllGlobals();
  highlightWords.set(true);
});

describe('TranscriptDisplay word timings', () => {
  it('asks for the words of the file once it is loaded', async () => {
    render(TranscriptDisplay, { props: { file, totalSegments: 1, speakerList: [] } });
    await settle();
    const [url, config] = wordRequests()[0] ?? [];
    expect(url).toBe('/files/file-1/segments');
    expect(config.params).toMatchObject({ include: 'words' });
    expect(config.params).not.toHaveProperty('segment_offset');
    expect(wordRequests()).toHaveLength(1);
  });

  it('asks again, unmasked, when the reader shows the original', async () => {
    const { rerender } = render(TranscriptDisplay, {
      props: { file, totalSegments: 1, speakerList: [] },
    });
    await settle();
    await rerender({ showOriginal: true });
    await settle();
    expect(wordRequests()).toHaveLength(2);
    expect(wordRequests()[1]?.[1].params.redact).toBe(false);
  });

  it('does not ask while "Highlight words" is off', async () => {
    highlightWords.set(false);
    render(TranscriptDisplay, { props: { file, totalSegments: 1, speakerList: [] } });
    await settle();
    expect(wordRequests()).toHaveLength(0);
  });

  it('asks for the words when only "Show uncertain words" is on', async () => {
    highlightWords.set(false);
    showUncertainWords.set(true);
    render(TranscriptDisplay, { props: { file, totalSegments: 1, speakerList: [] } });
    await settle();
    expect(wordRequests()).toHaveLength(1);
    showUncertainWords.set(false);
  });

  it('the header button flips "Show uncertain words" and reports it pressed', async () => {
    const { getByRole } = render(TranscriptDisplay, {
      props: { file, totalSegments: 1, speakerList: [] },
    });
    await settle();
    const button = getByRole('button', { name: 'transcriptView.showUncertainWords' });
    expect(button.getAttribute('aria-pressed')).toBe('false');
    await fireEvent.click(button);
    expect(get(showUncertainWords)).toBe(true);
    expect(button.getAttribute('aria-pressed')).toBe('true');
    showUncertainWords.set(false);
  });

  it('keeps the transcript when the request fails', async () => {
    axiosGet.mockRejectedValue(new Error('boom'));
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const { container } = render(TranscriptDisplay, {
      props: { file, totalSegments: 1, speakerList: [] },
    });
    await settle();
    expect(container.querySelector('[data-segment-id="a"]')).toBeTruthy();
    expect(warn).toHaveBeenCalled();
    warn.mockRestore();
  });
});
