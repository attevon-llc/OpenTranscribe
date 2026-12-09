import { describe, it, expect } from 'vitest';
import { classifyFatal, sessionGone } from './hlsErrors';

describe('classifyFatal', () => {
  it('reads a 503 answer as busy (the server has no free playback slot)', () => {
    expect(classifyFatal({ type: 'networkError', response: { code: 503 } })).toBe('busy');
  });

  it('reads any other network failure as network (404 is an expired or revoked token)', () => {
    expect(classifyFatal({ type: 'networkError', response: { code: 404 } })).toBe('network');
    expect(classifyFatal({ type: 'networkError' })).toBe('network');
  });

  it('reads a media error as media and anything else as unsupported', () => {
    expect(classifyFatal({ type: 'mediaError' })).toBe('media');
    expect(classifyFatal({ type: 'otherError' })).toBe('unsupported');
    expect(classifyFatal({ type: 'muxError' })).toBe('unsupported');
  });
});

describe('sessionGone', () => {
  it('reads a 404 answer as a session that no retry brings back', () => {
    expect(sessionGone({ type: 'networkError', response: { code: 404 } })).toBe(true);
  });

  it('leaves every other failure to hls.js', () => {
    expect(sessionGone({ type: 'networkError', response: { code: 503 } })).toBe(false);
    expect(sessionGone({ type: 'networkError', response: { code: 0 } })).toBe(false);
    expect(sessionGone({ type: 'networkError' })).toBe(false);
    expect(sessionGone({ type: 'mediaError', response: { code: 404 } })).toBe(false);
  });
});
