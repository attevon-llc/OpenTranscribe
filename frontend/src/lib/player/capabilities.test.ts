import { describe, it, expect, vi, afterEach } from 'vitest';
import { cannotDecodeStream, cannotPlay } from './capabilities';

function stubCanPlayType(answer: '' | 'maybe' | 'probably') {
  const spy = vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockImplementation(() => answer);
  return spy;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('cannotPlay', () => {
  it('is true only when the browser answers with the empty string (Linux Chromium and HEVC)', () => {
    const spy = stubCanPlayType('');
    expect(cannotPlay('video/mp4; codecs="hvc1.1.6.L120.B0, mp4a.40.2"')).toBe(true);
    expect(spy).toHaveBeenCalledWith('video/mp4; codecs="hvc1.1.6.L120.B0, mp4a.40.2"');
  });

  it('is false for "maybe" and "probably": the check can only demote, never promote', () => {
    stubCanPlayType('maybe');
    expect(cannotPlay('video/mp4; codecs="avc1.640028, mp4a.40.2"')).toBe(false);
    stubCanPlayType('probably');
    expect(cannotPlay('video/mp4; codecs="avc1.640028, mp4a.40.2"')).toBe(false);
  });

  it('is false when the server sent no type to check (a legacy row)', () => {
    const spy = stubCanPlayType('');
    expect(cannotPlay(null)).toBe(false);
    expect(cannotPlay(undefined)).toBe(false);
    expect(cannotPlay('')).toBe(false);
    expect(spy).not.toHaveBeenCalled();
  });
});

describe('cannotDecodeStream', () => {
  const HEVC = 'video/mp4; codecs="hvc1.1.6.L120.B0, mp4a.40.2"';

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('asks Media Source Extensions, which hls.js appends through', () => {
    const isTypeSupported = vi.fn().mockReturnValue(false);
    vi.stubGlobal('MediaSource', { isTypeSupported });
    expect(cannotDecodeStream(HEVC)).toBe(true);
    expect(isTypeSupported).toHaveBeenCalledWith(HEVC);

    isTypeSupported.mockReturnValue(true);
    expect(cannotDecodeStream(HEVC)).toBe(false);
  });

  it('uses ManagedMediaSource where MediaSource is missing (iOS Safari 17.1+)', () => {
    vi.stubGlobal('MediaSource', undefined);
    vi.stubGlobal('ManagedMediaSource', { isTypeSupported: () => false });
    expect(cannotDecodeStream(HEVC)).toBe(true);
  });

  it('falls back to canPlayType where neither exists (Safari playing HLS natively)', () => {
    vi.stubGlobal('MediaSource', undefined);
    vi.stubGlobal('ManagedMediaSource', undefined);
    stubCanPlayType('');
    expect(cannotDecodeStream(HEVC)).toBe(true);
    stubCanPlayType('maybe');
    expect(cannotDecodeStream(HEVC)).toBe(false);
  });

  it('trusts the server when it sent no type', () => {
    vi.stubGlobal('MediaSource', { isTypeSupported: () => false });
    expect(cannotDecodeStream(null)).toBe(false);
    expect(cannotDecodeStream(undefined)).toBe(false);
  });
});
