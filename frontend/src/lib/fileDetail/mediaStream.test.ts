import { describe, it, expect, vi, beforeEach } from 'vitest';

const mocks = vi.hoisted(() => ({
  MediaPreparingError: class extends Error {
    constructor(readonly forced: boolean) {
      super('preparing');
    }
  },
  getMediaStreamUrl: vi.fn(),
  getCachedUrlInfo: vi.fn(),
  createUrlRefresher: vi.fn(),
  clearMediaUrlCache: vi.fn(),
  openPlaybackSession: vi.fn(),
  PlaybackBusyError: class PlaybackBusyError extends Error {},
}));
vi.mock('$lib/api/mediaUrl', () => mocks);
const capabilities = vi.hoisted(() => ({ cannotPlay: vi.fn(), cannotDecodeStream: vi.fn() }));
vi.mock('$lib/player/capabilities', () => capabilities);

import { createMediaStream, createMediaStreamController } from './mediaStream';
import { defined } from '$testMocks/defined';

const stopFns: Array<ReturnType<typeof vi.fn>> = [];

beforeEach(() => {
  vi.clearAllMocks();
  stopFns.length = 0;
  capabilities.cannotPlay.mockReturnValue(false);
  capabilities.cannotDecodeStream.mockReturnValue(false);
  mocks.getMediaStreamUrl.mockResolvedValue('https://s3/x');
  mocks.createUrlRefresher.mockImplementation(() => {
    const stop = vi.fn();
    stopFns.push(stop);
    return { stop };
  });
});

describe('createMediaStream while the redacted copy renders', () => {
  it('reports who forced the wait, with no URL and no refresher to run', async () => {
    mocks.getMediaStreamUrl.mockRejectedValue(new mocks.MediaPreparingError(true));

    const target = await createMediaStream(vi.fn()).open('f1');

    expect(target).toEqual({
      url: '',
      contentType: '',
      playbackMode: null,
      delivery: 'progressive',
      preparing: { forced: true },
    });
    expect(mocks.createUrlRefresher).not.toHaveBeenCalled();
  });

  it('passes the owner reveal through and still rejects every other failure', async () => {
    mocks.getCachedUrlInfo.mockReturnValue(null);
    await createMediaStream(vi.fn()).open('f1', false, false);
    expect(mocks.getMediaStreamUrl).toHaveBeenCalledWith('f1', 'video', { redact: false });

    mocks.getMediaStreamUrl.mockRejectedValue(new Error('boom'));
    await expect(createMediaStream(vi.fn()).open('f1')).rejects.toThrow('boom');
  });
});

describe('createMediaStream', () => {
  it('returns the URL with the served type and refreshes on its real expiry', async () => {
    vi.spyOn(Date, 'now').mockReturnValue(1_000_000);
    mocks.getCachedUrlInfo.mockReturnValue({
      contentType: 'audio/mp4',
      playback: 'audio_only',
      delivery: 'progressive',
      expiresAt: 1_000_000 + 600_000,
    });
    const onRefresh = vi.fn();

    const target = await createMediaStream(onRefresh).open('f1');

    expect(mocks.clearMediaUrlCache).toHaveBeenCalledWith('f1');
    expect(target).toEqual({
      url: 'https://s3/x',
      contentType: 'audio/mp4',
      playbackMode: 'audio_only',
      delivery: 'progressive',
      preparing: null,
    });
    expect(mocks.createUrlRefresher).toHaveBeenCalledWith('f1', onRefresh, 600);
    vi.restoreAllMocks();
  });

  it('keeps the prefetched URL on first load, floors the refresh at 60s, defaults to 300s', async () => {
    vi.spyOn(Date, 'now').mockReturnValue(1_000_000);
    mocks.getCachedUrlInfo.mockReturnValueOnce({ expiresAt: 1_000_000 + 5_000 });
    const stream = createMediaStream(vi.fn());

    await stream.open('f1', true);
    expect(mocks.clearMediaUrlCache).not.toHaveBeenCalled();
    expect(defined(mocks.createUrlRefresher.mock.calls[0])[2]).toBe(60);

    mocks.getCachedUrlInfo.mockReturnValueOnce(null);
    expect(await stream.open('f1')).toMatchObject({ contentType: '', playbackMode: null });
    expect(defined(mocks.createUrlRefresher.mock.calls[1])[2]).toBe(300);
    vi.restoreAllMocks();
  });

  it('stops the previous refresher on re-open and on stop()', async () => {
    mocks.getCachedUrlInfo.mockReturnValue(null);
    const stream = createMediaStream(vi.fn());

    await stream.open('f1');
    await stream.open('f1');
    expect(stopFns[0]).toHaveBeenCalledTimes(1);

    stream.stop();
    stream.stop();
    expect(stopFns[1]).toHaveBeenCalledTimes(1);
  });

  it('rejects when the media is unavailable, with no refresher left running', async () => {
    mocks.getCachedUrlInfo.mockReturnValue(null);
    const stream = createMediaStream(vi.fn());
    await stream.open('f1');
    mocks.getMediaStreamUrl.mockRejectedValueOnce(new Error('404'));

    await expect(stream.open('f1')).rejects.toThrow('404');
    expect(stopFns[0]).toHaveBeenCalledTimes(1);
    expect(mocks.createUrlRefresher).toHaveBeenCalledTimes(1);
  });
});

const HEVC = 'video/mp4; codecs="hvc1.1.6.L120.B0, mp4a.40.2"';

describe('client capability check', () => {
  it('asks for an HLS session when the browser cannot play the stored original', async () => {
    vi.spyOn(Date, 'now').mockReturnValue(1_000_000);
    capabilities.cannotPlay.mockReturnValue(true);
    mocks.getCachedUrlInfo
      .mockReturnValueOnce({
        contentType: 'video/mp4',
        playback: 'original',
        delivery: 'progressive',
        mime: HEVC,
        expiresAt: 1_000_000 + 600_000,
      })
      .mockReturnValueOnce({
        contentType: '',
        playback: 'transcoded',
        delivery: 'hls',
        mime: null,
        expiresAt: 1_000_000 + 900_000,
      });
    mocks.openPlaybackSession.mockResolvedValue('/api/files/f1/hls/t/main.m3u8');

    const target = await createMediaStream(vi.fn()).open('f1');

    expect(capabilities.cannotPlay).toHaveBeenCalledWith(HEVC);
    expect(mocks.openPlaybackSession).toHaveBeenCalledWith('f1', 'client_codec');
    expect(target).toEqual({
      url: '/api/files/f1/hls/t/main.m3u8',
      contentType: '',
      playbackMode: 'transcoded',
      delivery: 'hls',
      preparing: null,
    });
    expect(mocks.createUrlRefresher).toHaveBeenCalledWith('f1', expect.any(Function), 900);
    vi.restoreAllMocks();
  });

  it('keeps direct play when the browser can play it, and never checks an HLS or rendition URL', async () => {
    const info = (playback: string, delivery: string) => ({
      contentType: 'video/mp4',
      playback,
      delivery,
      mime: HEVC,
      expiresAt: Date.now() + 600_000,
    });

    mocks.getCachedUrlInfo.mockReturnValue(info('original', 'progressive'));
    expect(await createMediaStream(vi.fn()).open('f1')).toMatchObject({
      url: 'https://s3/x',
      playbackMode: 'original',
      delivery: 'progressive',
    });

    capabilities.cannotPlay.mockReturnValue(true);
    mocks.getCachedUrlInfo.mockReturnValue(info('transcoded', 'hls'));
    expect(await createMediaStream(vi.fn()).open('f1')).toMatchObject({
      playbackMode: 'transcoded',
      delivery: 'hls',
    });
    mocks.getCachedUrlInfo.mockReturnValue(info('unavailable', 'progressive'));
    expect(await createMediaStream(vi.fn()).open('f1')).toMatchObject({
      playbackMode: 'unavailable',
      delivery: 'progressive',
    });
    expect(mocks.openPlaybackSession).not.toHaveBeenCalled();
  });

  it('asks for the transcode when the browser cannot decode a remuxed picture', async () => {
    const remuxed = {
      contentType: '',
      playback: 'remuxed',
      delivery: 'hls',
      mime: 'video/mp4; codecs="hvc1.1.6.L120.B0, mp4a.40.2"',
      expiresAt: Date.now() + 600_000,
    };
    capabilities.cannotDecodeStream.mockReturnValue(true);
    mocks.getCachedUrlInfo
      .mockReturnValueOnce(remuxed)
      .mockReturnValueOnce({ ...remuxed, playback: 'transcoded', mime: null });
    mocks.openPlaybackSession.mockResolvedValue('/api/files/f1/hls/t/main.m3u8');

    const target = await createMediaStream(vi.fn()).open('f1');

    expect(capabilities.cannotDecodeStream).toHaveBeenCalledWith(remuxed.mime);
    expect(mocks.openPlaybackSession).toHaveBeenCalledWith('f1', 'client_codec');
    expect(target).toMatchObject({ playbackMode: 'transcoded', delivery: 'hls' });
  });

  it('keeps a remuxed session the browser can decode, and checks no other HLS mode', async () => {
    const info = (playback: string) => ({
      contentType: '',
      playback,
      delivery: 'hls',
      mime: HEVC,
      expiresAt: Date.now() + 600_000,
    });
    mocks.getCachedUrlInfo.mockReturnValue(info('remuxed'));
    expect(await createMediaStream(vi.fn()).open('f1')).toMatchObject({ playbackMode: 'remuxed' });

    capabilities.cannotDecodeStream.mockReturnValue(true);
    mocks.getCachedUrlInfo.mockReturnValue(info('transcoded'));
    expect(await createMediaStream(vi.fn()).open('f1')).toMatchObject({
      playbackMode: 'transcoded',
    });
    expect(mocks.openPlaybackSession).not.toHaveBeenCalled();
  });

  it('checks nothing for a legacy row with no mime', async () => {
    capabilities.cannotPlay.mockImplementation((mime: string | null) => mime !== null);
    mocks.getCachedUrlInfo.mockReturnValue({
      contentType: 'video/mp4',
      playback: 'original',
      delivery: 'progressive',
      mime: null,
      expiresAt: Date.now() + 600_000,
    });
    const target = await createMediaStream(vi.fn()).open('f1');
    expect(target).toMatchObject({ url: 'https://s3/x', playbackMode: 'original' });
    expect(mocks.openPlaybackSession).not.toHaveBeenCalled();
  });
});

describe('reopen', () => {
  it('opens a new session with the reason and restarts the refresher on it', async () => {
    mocks.getCachedUrlInfo.mockReturnValue(null);
    const stream = createMediaStream(vi.fn());
    await stream.open('f1');

    mocks.openPlaybackSession.mockResolvedValue('/hls/new/main.m3u8');
    mocks.getCachedUrlInfo.mockReturnValue({
      contentType: '',
      playback: 'transcoded',
      delivery: 'hls',
      mime: null,
      expiresAt: Date.now() + 1_200_000,
    });
    const target = await stream.reopen('f1', 'media_error');

    expect(mocks.openPlaybackSession).toHaveBeenCalledWith('f1', 'media_error');
    expect(stopFns[0]).toHaveBeenCalledTimes(1);
    expect(mocks.createUrlRefresher).toHaveBeenCalledTimes(2);
    expect(target).toMatchObject({
      url: '/hls/new/main.m3u8',
      playbackMode: 'transcoded',
      delivery: 'hls',
    });
  });

  it('rejects with the session error and leaves no refresher running', async () => {
    mocks.getCachedUrlInfo.mockReturnValue(null);
    const stream = createMediaStream(vi.fn());
    await stream.open('f1');
    mocks.openPlaybackSession.mockRejectedValue(new Error('busy'));

    await expect(stream.reopen('f1', 'expired')).rejects.toThrow('busy');
    expect(stopFns[0]).toHaveBeenCalledTimes(1);
    expect(mocks.createUrlRefresher).toHaveBeenCalledTimes(1);
  });
});

describe('createMediaStreamController', () => {
  function sinkAndController() {
    const sink = {
      refreshed: vi.fn(),
      apply: vi.fn(),
      transport: vi.fn(),
      failed: vi.fn(),
    };
    return { sink, controller: createMediaStreamController(sink) };
  }

  beforeEach(() => {
    mocks.getCachedUrlInfo.mockReturnValue({
      contentType: 'video/mp4',
      playback: 'original',
      delivery: 'progressive',
      mime: null,
      expiresAt: Date.now() + 600_000,
    });
  });

  it('asks for the original when the reader plays it while the redacted copy renders', async () => {
    const { sink, controller } = sinkAndController();
    mocks.getMediaStreamUrl.mockResolvedValue('https://s3/original');

    await controller.setup('f1', false, false);

    expect(mocks.getMediaStreamUrl).toHaveBeenCalledWith('f1', 'video', { redact: false });
    expect(sink.apply).toHaveBeenCalledWith(
      expect.objectContaining({ url: 'https://s3/original' })
    );
  });

  it('applies the resolved stream and starts from ready', async () => {
    const { sink, controller } = sinkAndController();

    await controller.setup('f1');

    expect(sink.transport).toHaveBeenCalledWith('ready');
    expect(sink.apply).toHaveBeenCalledWith({
      url: 'https://s3/x',
      contentType: 'video/mp4',
      playbackMode: 'original',
      delivery: 'progressive',
      preparing: null,
    });
    expect(sink.failed).not.toHaveBeenCalled();
  });

  it('shows busy, and not an unavailable file, when a session has no free slot', async () => {
    const { sink, controller } = sinkAndController();
    mocks.getMediaStreamUrl.mockRejectedValueOnce(new mocks.PlaybackBusyError());

    await controller.setup('f1');

    expect(sink.transport).toHaveBeenLastCalledWith('busy');
    expect(sink.apply).not.toHaveBeenCalled();
    expect(sink.failed).not.toHaveBeenCalled();
  });

  it('reports a file that cannot be shown at all', async () => {
    const { sink, controller } = sinkAndController();
    vi.spyOn(console, 'error').mockImplementation(() => {});
    mocks.getMediaStreamUrl.mockRejectedValueOnce(new Error('404'));

    await controller.setup('f1');

    expect(sink.failed).toHaveBeenCalledTimes(1);
    expect(sink.apply).not.toHaveBeenCalled();
    vi.restoreAllMocks();
  });

  it('re-opens with the reason: preparing first, then the new stream', async () => {
    const { sink, controller } = sinkAndController();
    mocks.openPlaybackSession.mockResolvedValueOnce('/hls/n/main.m3u8');

    await controller.reopen('f1', 'expired');

    expect(mocks.openPlaybackSession).toHaveBeenCalledWith('f1', 'expired');
    expect(sink.transport).toHaveBeenCalledWith('preparing');
    expect(sink.apply).toHaveBeenCalledWith(expect.objectContaining({ url: '/hls/n/main.m3u8' }));
  });

  it('a failed re-open is busy for a full server and unavailable otherwise', async () => {
    const { sink, controller } = sinkAndController();
    vi.spyOn(console, 'error').mockImplementation(() => {});

    mocks.openPlaybackSession.mockRejectedValueOnce(new mocks.PlaybackBusyError());
    await controller.reopen('f1', 'media_error');
    expect(sink.transport).toHaveBeenLastCalledWith('busy');

    mocks.openPlaybackSession.mockRejectedValueOnce(new Error('404'));
    await controller.reopen('f1', 'media_error');
    expect(sink.transport).toHaveBeenLastCalledWith('unavailable');
    expect(sink.apply).not.toHaveBeenCalled();
    vi.restoreAllMocks();
  });
});
