import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, waitFor } from '@testing-library/svelte';

vi.mock('$components/player/VideoPlayer.svelte', async () => ({
  default: (await import('./VideoPlayerTestStub.svelte')).default,
}));
vi.mock('$components/player/WaveformPlayer.svelte', () => ({ default: () => {} }));

vi.mock('$stores/app/locale', async () => {
  const { readable } = await import('svelte/store');
  return { t: readable((key: string) => key), locale: readable('en') };
});
vi.mock('$lib/fileDetail/speakerTimeline', async (importActual) => ({
  ...(await importActual<typeof import('$lib/fileDetail/speakerTimeline')>()),
  fetchSpeakerTimeline: vi.fn(),
}));
vi.mock('./SpeakerTimeline.svelte', async () => ({
  default: (await import('./SpeakerTimelineTestStub.svelte')).default,
}));

import { fetchSpeakerTimeline } from '$lib/fileDetail/speakerTimeline';
import { timelineSeek } from './SpeakerTimelineTestStub.svelte';
import FilePlayer from './FilePlayer.svelte';
import { seeks } from './VideoPlayerTestStub.svelte';
import type { MediaFileDetail } from '$lib/types/media';

const FILE: MediaFileDetail = {
  uuid: 'f1',
  filename: 'a.mp4',
  upload_time: '2026-01-01T00:00:00Z',
  content_type: 'video/mp4',
  status: 'completed',
  transcript_segments: [],
};

function setup(props: Record<string, unknown> = {}) {
  const schedule = vi.fn();
  const onSeekDone = vi.fn();
  const result = render(FilePlayer, {
    props: { file: FILE, videoUrl: 'https://s3/x', schedule, ...props },
    events: { initialSeekDone: onSeekDone },
  });
  return { ...result, schedule, onSeekDone, api: result.component };
}

beforeEach(() => {
  seeks.length = 0;
});

describe('FilePlayer', () => {
  it('performs the ?t= seek once the player element exists, and reports it consumed', async () => {
    const { onSeekDone } = setup({ initialSeekTime: 42 });

    await waitFor(() => expect(seeks).toEqual([42]));
    expect(onSeekDone).toHaveBeenCalledTimes(1);
  });

  it('does not seek without a deep link', async () => {
    const { schedule } = setup({ initialSeekTime: null });
    await waitFor(() => expect(schedule).toHaveBeenCalled());
    expect(seeks).toEqual([]);
  });

  it('waits for a stream URL before it can initialize', async () => {
    setup({ videoUrl: '', initialSeekTime: 5 });
    await Promise.resolve();
    expect(seeks).toEqual([]);
  });

  it('seeks with half a second of lead-in, never before zero', () => {
    const { api } = setup();
    api.seekToTime(10);
    api.seekToTime(0.2);
    expect(seeks).toEqual([9.5, 0]);
  });

  it('shows the waveform only for completed audio or video', () => {
    expect(setup().container.querySelectorAll('.waveform-section')).toHaveLength(1);
  });

  it.each<MediaFileDetail>([
    { ...FILE, status: 'processing' },
    { ...FILE, content_type: 'application/pdf' },
  ])('hides the waveform for %o', (file) => {
    expect(setup({ file }).container.querySelector('.waveform-section')).toBeNull();
  });

  it('queues a seek while playback is preparing and applies it when ready', async () => {
    const { api, rerender } = setup({ transport: 'preparing' });
    api.seekToTime(60);
    expect(seeks).toEqual([]);
    await rerender({ transport: 'ready' });
    await waitFor(() => expect(seeks).toEqual([59.5]));
  });

  it('keeps only the latest seek asked for while preparing', async () => {
    const { api, rerender } = setup({ transport: 'preparing' });
    api.seekToTime(10);
    api.seekToTime(20);
    await rerender({ transport: 'ready' });
    await waitFor(() => expect(seeks).toEqual([19.5]));
  });

  it('shows the preparing overlay only while preparing', async () => {
    const { container, rerender } = setup({ transport: 'preparing' });
    expect(container.querySelector('[data-status="preparing"]')?.textContent).toContain(
      'videoPlayer.preparingPlayback'
    );
    await rerender({ transport: 'ready' });
    expect(container.querySelector('[data-status]')).toBeNull();
  });

  it('shows the audio-only notice for the audio_only playback mode', () => {
    const { container } = setup({ playbackMode: 'audio_only' });
    expect(container.querySelector('[data-status="audioOnly"]')?.textContent).toContain(
      'videoPlayer.audioOnlyPreview'
    );
  });

  it.each(['original', 'converted'] as const)(
    'shows no notice for the %s playback mode',
    (playbackMode) => {
      const { container } = setup({ playbackMode });
      expect(container.querySelector('[data-status]')).toBeNull();
    }
  );

  it('renders the speaker timeline for a completed file and seeks to the turn start', async () => {
    vi.mocked(fetchSpeakerTimeline).mockResolvedValue({
      duration_s: 60,
      speakers: [],
      turns: [[12, 20, 1]],
    });
    const { container } = setup();
    await waitFor(() => expect(container.querySelector('[data-testid="timeline"]')).not.toBeNull());
    timelineSeek(12);
    expect(seeks).toEqual([12]);
  });

  it('renders no timeline when the endpoint fails', async () => {
    vi.mocked(fetchSpeakerTimeline).mockRejectedValue(new Error('500'));
    const { container } = setup();
    await waitFor(() => expect(fetchSpeakerTimeline).toHaveBeenCalled());
    expect(container.querySelector('[data-testid="timeline"]')).toBeNull();
  });
});
