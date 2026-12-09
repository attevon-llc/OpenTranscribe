/**
 * `attachHls` against a fake hls.js (the library is mocked, not the seam): the lazy load, the
 * hls.js and Safari-native attach paths, the one allowed media-error recovery, and how fatal
 * errors are classified for the player. hls.js 1.7.4 API:
 * https://github.com/video-dev/hls.js/blob/v1.7.4/docs/API.md
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const fake = vi.hoisted(() => {
  type Handler = (event: string, data: unknown) => void;
  const state = {
    supported: true,
    instances: [] as Array<{
      config: Record<string, unknown>;
      loadSource: ReturnType<typeof vi.fn>;
      attachMedia: ReturnType<typeof vi.fn>;
      recoverMediaError: ReturnType<typeof vi.fn>;
      stopLoad: ReturnType<typeof vi.fn>;
      destroy: ReturnType<typeof vi.fn>;
      emitError: (data: Record<string, unknown>) => void;
    }>,
  };
  class FakeHls {
    static Events = { ERROR: 'hlsError' };
    static ErrorTypes = { NETWORK_ERROR: 'networkError', MEDIA_ERROR: 'mediaError' };
    static isSupported() {
      return state.supported;
    }
    private handler: Handler | null = null;
    loadSource = vi.fn();
    attachMedia = vi.fn();
    recoverMediaError = vi.fn();
    stopLoad = vi.fn();
    destroy = vi.fn();
    constructor(public config: Record<string, unknown>) {
      state.instances.push(this as unknown as (typeof state.instances)[number]);
    }
    on(event: string, handler: Handler) {
      if (event === 'hlsError') this.handler = handler;
    }
    emitError(data: Record<string, unknown>) {
      this.handler?.('hlsError', data);
    }
  }
  return { state, FakeHls };
});

vi.mock('hls.js/light', () => ({ default: fake.FakeHls }));

import { attachHls } from './hlsSource';

function mediaElement(nativeHls = false): HTMLVideoElement {
  const media = document.createElement('video');
  vi.spyOn(media, 'canPlayType').mockImplementation((type) =>
    nativeHls && type === 'application/vnd.apple.mpegurl' ? 'maybe' : ''
  );
  return media;
}

const latest = () => fake.state.instances[fake.state.instances.length - 1]!;

beforeEach(() => {
  fake.state.supported = true;
  fake.state.instances.length = 0;
});

describe('attachHls with hls.js', () => {
  it('loads the source, attaches the element and starts at the requested position', async () => {
    const media = mediaElement();
    attachHls(media, 'https://x/main.m3u8', { startPosition: 42, onFatal: vi.fn() });
    await vi.waitFor(() => expect(fake.state.instances).toHaveLength(1));

    expect(latest().config).toMatchObject({
      startPosition: 42,
      maxBufferLength: 30,
      backBufferLength: 60,
    });
    expect(latest().loadSource).toHaveBeenCalledWith('https://x/main.m3u8');
    expect(latest().attachMedia).toHaveBeenCalledWith(media);
  });

  it('destroys the hls.js instance with the attachment', async () => {
    const attachment = attachHls(mediaElement(), 'u', { onFatal: vi.fn() });
    await vi.waitFor(() => expect(fake.state.instances).toHaveLength(1));
    attachment.destroy();
    expect(latest().destroy).toHaveBeenCalledTimes(1);
  });

  it('never creates hls.js when destroyed before the library has loaded', async () => {
    const attachment = attachHls(mediaElement(), 'u', { onFatal: vi.fn() });
    attachment.destroy();
    await vi.dynamicImportSettled();
    expect(fake.state.instances).toHaveLength(0);
  });

  it('recovers a fatal media error once, then reports the second', async () => {
    const onFatal = vi.fn();
    attachHls(mediaElement(), 'u', { onFatal });
    await vi.waitFor(() => expect(fake.state.instances).toHaveLength(1));

    latest().emitError({ fatal: true, type: 'mediaError', details: 'bufferAppendError' });
    expect(latest().recoverMediaError).toHaveBeenCalledTimes(1);
    expect(onFatal).not.toHaveBeenCalled();

    latest().emitError({ fatal: true, type: 'mediaError', details: 'bufferAppendError' });
    expect(latest().recoverMediaError).toHaveBeenCalledTimes(1);
    expect(onFatal).toHaveBeenCalledWith('media');
  });

  it('ignores non-fatal errors', async () => {
    const onFatal = vi.fn();
    attachHls(mediaElement(), 'u', { onFatal });
    await vi.waitFor(() => expect(fake.state.instances).toHaveLength(1));
    latest().emitError({ fatal: false, type: 'networkError', details: 'fragLoadError' });
    expect(onFatal).not.toHaveBeenCalled();
    expect(latest().recoverMediaError).not.toHaveBeenCalled();
  });

  it('gives a session up on its first 404, before hls.js has retried it', async () => {
    // With one variant hls.js retries even a 4xx fragment (no alternate to switch to) and only
    // turns fatal after fragLoadPolicy's six back-off retries, about 31 s. A 404 from a session
    // URL is an expired or revoked token, which no retry brings back.
    const onFatal = vi.fn();
    attachHls(mediaElement(), 'u', { onFatal });
    await vi.waitFor(() => expect(fake.state.instances).toHaveLength(1));

    latest().emitError({
      fatal: false,
      type: 'networkError',
      details: 'fragLoadError',
      response: { code: 404 },
    });
    expect(onFatal).toHaveBeenCalledTimes(1);
    expect(onFatal).toHaveBeenCalledWith('network');
    expect(latest().stopLoad).toHaveBeenCalledTimes(1);

    latest().emitError({
      fatal: true,
      type: 'networkError',
      details: 'fragLoadError',
      response: { code: 404 },
    });
    expect(onFatal).toHaveBeenCalledTimes(1);
  });

  it('leaves a non-fatal 503 to hls.js, which retries it', async () => {
    const onFatal = vi.fn();
    attachHls(mediaElement(), 'u', { onFatal });
    await vi.waitFor(() => expect(fake.state.instances).toHaveLength(1));
    latest().emitError({
      fatal: false,
      type: 'networkError',
      details: 'fragLoadError',
      response: { code: 503 },
    });
    expect(onFatal).not.toHaveBeenCalled();
    expect(latest().stopLoad).not.toHaveBeenCalled();
  });

  it('reports a fatal network error and a 503 answer as busy, once', async () => {
    const onFatal = vi.fn();
    attachHls(mediaElement(), 'u', { onFatal });
    await vi.waitFor(() => expect(fake.state.instances).toHaveLength(1));

    latest().emitError({
      fatal: true,
      type: 'networkError',
      details: 'manifestLoadError',
      response: { code: 503 },
    });
    expect(onFatal).toHaveBeenCalledTimes(1);
    expect(onFatal).toHaveBeenCalledWith('busy');
  });

  it('reports a fatal network error as network (an expired or revoked token answers 404)', async () => {
    const onFatal = vi.fn();
    attachHls(mediaElement(), 'u', { onFatal });
    await vi.waitFor(() => expect(fake.state.instances).toHaveLength(1));
    latest().emitError({
      fatal: true,
      type: 'networkError',
      details: 'fragLoadError',
      response: { code: 404 },
    });
    expect(onFatal).toHaveBeenCalledWith('network');
  });

  it('stops reporting after destroy', async () => {
    const onFatal = vi.fn();
    const attachment = attachHls(mediaElement(), 'u', { onFatal });
    await vi.waitFor(() => expect(fake.state.instances).toHaveLength(1));
    attachment.destroy();
    latest().emitError({ fatal: true, type: 'networkError', details: 'x' });
    expect(onFatal).not.toHaveBeenCalled();
  });
});

describe('attachHls without MediaSource', () => {
  it('plays the playlist natively when the element can (Safari)', async () => {
    fake.state.supported = false;
    const media = mediaElement(true);
    attachHls(media, 'https://x/main.m3u8', { startPosition: 30, onFatal: vi.fn() });
    await vi.waitFor(() => expect(media.getAttribute('src')).toBe('https://x/main.m3u8'));
    expect(fake.state.instances).toHaveLength(0);

    media.dispatchEvent(new Event('loadedmetadata'));
    expect(media.currentTime).toBe(30);
  });

  it('reports a native decode error as a fatal media error', async () => {
    fake.state.supported = false;
    const media = mediaElement(true);
    const onFatal = vi.fn();
    attachHls(media, 'u', { onFatal });
    await vi.waitFor(() => expect(media.getAttribute('src')).toBe('u'));
    Object.defineProperty(media, 'error', { value: { code: 3 }, configurable: true });
    media.dispatchEvent(new Event('error'));
    expect(onFatal).toHaveBeenCalledWith('media');
  });

  it('reports a native network error as network', async () => {
    fake.state.supported = false;
    const media = mediaElement(true);
    const onFatal = vi.fn();
    attachHls(media, 'u', { onFatal });
    await vi.waitFor(() => expect(media.getAttribute('src')).toBe('u'));
    Object.defineProperty(media, 'error', { value: { code: 2 }, configurable: true });
    media.dispatchEvent(new Event('error'));
    expect(onFatal).toHaveBeenCalledWith('network');
  });

  it('clears the element source on destroy', async () => {
    fake.state.supported = false;
    const media = mediaElement(true);
    const attachment = attachHls(media, 'u', { onFatal: vi.fn() });
    await vi.waitFor(() => expect(media.getAttribute('src')).toBe('u'));
    attachment.destroy();
    expect(media.hasAttribute('src')).toBe(false);
  });

  it('reports unsupported when neither path exists', async () => {
    fake.state.supported = false;
    const onFatal = vi.fn();
    attachHls(mediaElement(false), 'u', { onFatal });
    await vi.waitFor(() => expect(onFatal).toHaveBeenCalledWith('unsupported'));
  });
});
