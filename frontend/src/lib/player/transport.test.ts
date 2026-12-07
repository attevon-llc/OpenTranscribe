import { describe, it, expect } from 'vitest';
import { createReopenGuard, directPlayFailed, outcomeOfFatal } from './transport';

describe('outcomeOfFatal', () => {
  it('shows busy for a full server and never reopens (the user retries)', () => {
    expect(outcomeOfFatal('busy')).toEqual({ transport: 'busy', reopen: null });
  });

  it('reopens the session for an expired token and for a media failure', () => {
    expect(outcomeOfFatal('network')).toEqual({ transport: 'preparing', reopen: 'expired' });
    expect(outcomeOfFatal('media')).toEqual({ transport: 'preparing', reopen: 'media_error' });
  });

  it('is unavailable when the browser cannot play HLS at all', () => {
    expect(outcomeOfFatal('unsupported')).toEqual({ transport: 'unavailable', reopen: null });
  });
});

describe('createReopenGuard', () => {
  it('allows one reopen until playback has actually progressed', () => {
    const guard = createReopenGuard();
    expect(guard.tryReopen()).toBe(true);
    expect(guard.tryReopen()).toBe(false);
    guard.rearm();
    expect(guard.tryReopen()).toBe(true);
    expect(guard.tryReopen()).toBe(false);
  });
});

describe('directPlayFailed', () => {
  const DECODE = 3;
  const SRC_NOT_SUPPORTED = 4;
  const NETWORK = 2;

  it('is true for a decode or unsupported-source error on a direct original', () => {
    expect(directPlayFailed({ delivery: 'progressive', playbackMode: 'original' }, DECODE)).toBe(
      true
    );
    expect(
      directPlayFailed({ delivery: 'progressive', playbackMode: null }, SRC_NOT_SUPPORTED)
    ).toBe(true);
  });

  it('is false for a network error (a retry is not a new route) and for no error', () => {
    expect(directPlayFailed({ delivery: 'progressive', playbackMode: 'original' }, NETWORK)).toBe(
      false
    );
    expect(directPlayFailed({ delivery: 'progressive', playbackMode: 'original' }, undefined)).toBe(
      false
    );
  });

  it('is false once the file is already a session or a rendition', () => {
    expect(directPlayFailed({ delivery: 'hls', playbackMode: 'transcoded' }, DECODE)).toBe(false);
    expect(directPlayFailed({ delivery: 'progressive', playbackMode: 'unavailable' }, DECODE)).toBe(
      false
    );
  });
});
