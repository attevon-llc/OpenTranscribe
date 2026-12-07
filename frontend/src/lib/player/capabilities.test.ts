import { describe, it, expect, vi, afterEach } from 'vitest';
import { cannotPlay } from './capabilities';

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
