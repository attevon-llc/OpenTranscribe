/**
 * Handing a playback session back when the viewer leaves: the release URL is derived from the
 * playlist URL, goes out as a beacon (never blocking the page), falls back to a keepalive fetch,
 * and a failure of either is swallowed (the engine's idle timeout still frees the slot).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { releaseHlsSession, releaseUrlOf } from './hlsRelease';

const PLAYLIST = '/api/files/5b1b7b1e-9f0e-4f6c-8a0f-0d2b2f0f1c11/hls/abc.def/main.m3u8';
const RELEASE = '/api/files/5b1b7b1e-9f0e-4f6c-8a0f-0d2b2f0f1c11/hls/abc.def/release';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('releaseUrlOf', () => {
  it('replaces the playlist name with the release route', () => {
    expect(releaseUrlOf(PLAYLIST)).toBe(RELEASE);
    expect(releaseUrlOf(`https://api.test${PLAYLIST}`)).toBe(`https://api.test${RELEASE}`);
  });

  it('drops a query or fragment and refuses anything that is not a session playlist', () => {
    expect(releaseUrlOf(`${PLAYLIST}?x=1`)).toBe(RELEASE);
    expect(releaseUrlOf('https://storage.test/original.mp4?sig=1')).toBeNull();
    expect(releaseUrlOf('u1')).toBeNull();
    expect(releaseUrlOf('')).toBeNull();
  });
});

/** A `fetch` that records what it was asked and answers `outcome`. */
function recordingFetch(outcome: () => Promise<Response>) {
  const sent: Array<{ url: string; init: RequestInit | undefined }> = [];
  vi.stubGlobal('fetch', (url: string, init?: RequestInit) => {
    sent.push({ url, init });
    return outcome();
  });
  return sent;
}

const noContent = () => Promise.resolve(new Response(null, { status: 204 }));
const KEEPALIVE_POST = { method: 'POST', keepalive: true, credentials: 'include' };

describe('releaseHlsSession', () => {
  it('queues a bodiless beacon and sends nothing else', () => {
    const beacons: string[] = [];
    vi.stubGlobal('navigator', {
      sendBeacon: (url: string, ...body: unknown[]) => {
        beacons.push(url, ...body.map(String));
        return true;
      },
    });
    const sent = recordingFetch(noContent);

    releaseHlsSession(PLAYLIST);

    expect(beacons).toEqual([RELEASE]);
    expect(sent).toEqual([]);
  });

  it('falls back to a keepalive POST when the browser will not queue the beacon', () => {
    vi.stubGlobal('navigator', { sendBeacon: () => false });
    const sent = recordingFetch(noContent);

    releaseHlsSession(PLAYLIST);

    expect(sent).toEqual([{ url: RELEASE, init: KEEPALIVE_POST }]);
  });

  it('falls back to a keepalive POST when there is no sendBeacon at all', () => {
    vi.stubGlobal('navigator', {});
    const sent = recordingFetch(noContent);

    releaseHlsSession(PLAYLIST);

    expect(sent).toEqual([{ url: RELEASE, init: KEEPALIVE_POST }]);
  });

  it('leaves no rejection behind when the request fails', async () => {
    vi.stubGlobal('navigator', {});
    const sent = recordingFetch(() => Promise.reject(new TypeError('offline')));

    const result = releaseHlsSession(PLAYLIST);
    await Promise.resolve();

    expect(result).toBeUndefined();
    expect(sent).toHaveLength(1);
  });

  it('swallows a beacon that throws', () => {
    vi.stubGlobal('navigator', {
      sendBeacon: () => {
        throw new TypeError('blocked');
      },
    });
    const sent = recordingFetch(noContent);

    expect(releaseHlsSession(PLAYLIST)).toBeUndefined();
    expect(sent).toEqual([]);
  });

  it('sends nothing for a URL that is not an HLS session', () => {
    const beacons: string[] = [];
    vi.stubGlobal('navigator', {
      sendBeacon: (url: string) => {
        beacons.push(url);
        return true;
      },
    });

    releaseHlsSession('https://storage.test/original.mp4');

    expect(beacons).toEqual([]);
  });
});
