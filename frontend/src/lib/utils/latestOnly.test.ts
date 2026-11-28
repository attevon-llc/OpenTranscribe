import { describe, it, expect } from 'vitest';
import { describeError, latestOnly } from './latestOnly';

/** A promise the test settles by hand, so two loads can finish in either order. */
function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('latestOnly', () => {
  it('passes through a single load: value, or the error with its message', async () => {
    const ok = latestOnly(async (q: string) => `rows for ${q}`);
    expect(await ok('a')).toEqual({ kind: 'ok', value: 'rows for a' });
    const boom = new Error('500');
    const failing = latestOnly(() => Promise.reject(boom));
    expect(await failing()).toEqual({ kind: 'error', message: '500', cause: boom });
  });

  it('an older load that settles last is superseded, whether it succeeded or failed', async () => {
    const calls = [deferred<string>(), deferred<string>(), deferred<string>()];
    let n = 0;
    const load = latestOnly(() => calls[n++]!.promise);

    const first = load();
    const second = load();
    calls[1]!.resolve('new');
    calls[0]!.resolve('stale');
    expect(await second).toEqual({ kind: 'ok', value: 'new' });
    expect(await first).toEqual({ kind: 'superseded' });

    const third = load();
    calls[2]!.reject(new Error('late failure'));
    expect(await third).toMatchObject({ kind: 'error' });
  });

  it('a superseded load that FAILS never reports an error', async () => {
    const calls = [deferred<string>(), deferred<string>()];
    let n = 0;
    const load = latestOnly(() => calls[n++]!.promise);
    const first = load();
    const second = load();
    calls[1]!.resolve('fresh');
    calls[0]!.reject(new Error('Network Error'));
    expect(await first).toEqual({ kind: 'superseded' });
    expect(await second).toEqual({ kind: 'ok', value: 'fresh' });
  });

  it('a cancelled request is not an error', async () => {
    const cancelled = Object.assign(new Error('canceled'), {
      code: 'ERR_CANCELED',
      name: 'CanceledError',
    });
    const load = latestOnly(() => Promise.reject(cancelled));
    expect(await load()).toEqual({ kind: 'cancelled' });
  });
});

describe('invalidate', () => {
  it('supersedes a call already in flight, whichever way it settles', async () => {
    const calls = [deferred<string>(), deferred<string>()];
    let n = 0;
    const load = latestOnly(() => calls[n++]!.promise);
    const ok = load();
    const failing = load();
    load.invalidate();
    calls[0]!.resolve('late');
    calls[1]!.reject(new Error('late failure'));
    expect(await ok).toEqual({ kind: 'superseded' });
    expect(await failing).toEqual({ kind: 'superseded' });
  });

  it('does not affect a call made afterwards', async () => {
    const load = latestOnly(async () => 'fresh');
    load.invalidate();
    expect(await load()).toEqual({ kind: 'ok', value: 'fresh' });
  });
});

describe('describeError', () => {
  it('renders a non-Error throw', () => {
    expect(describeError(new Error('boom'))).toBe('boom');
    expect(describeError('plain')).toBe('plain');
  });
});
