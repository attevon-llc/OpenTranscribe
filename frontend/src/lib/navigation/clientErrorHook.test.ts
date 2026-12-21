import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

const recover = vi.fn();

vi.mock('$lib/navigation/moduleLoadRecovery', () => ({
  recoverFromModuleLoadFailure: (...args: unknown[]) => recover(...args),
}));

import { handleClientError } from './clientErrorHook';

const URL_OF_PAGE = new URL('http://localhost:5173/');
const event = {
  url: URL_OF_PAGE,
  params: {},
  route: { id: '/' },
} as unknown as Parameters<typeof handleClientError>[0]['event'];

let consoleSpy: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  recover.mockReset();
  consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
});

afterEach(() => {
  consoleSpy.mockRestore();
});

describe('handleClientError', () => {
  it('logs an unknown error and hands it to the module-load recovery with the page URL', async () => {
    const error = new TypeError('Failed to fetch dynamically imported module: x/nodes/2.js');

    const result = await handleClientError({ kind: 'unknown', error, event });

    expect(result).toBeUndefined();
    expect(consoleSpy).toHaveBeenCalledWith(error);
    expect(recover).toHaveBeenCalledWith(error, URL_OF_PAGE);
  });

  it('leaves app errors to SvelteKit: no log, no recovery', async () => {
    const result = await handleClientError({
      kind: 'app',
      error: { message: 'Not allowed', status: 403 },
      event,
    } as Parameters<typeof handleClientError>[0]);

    expect(result).toBeUndefined();
    expect(consoleSpy).not.toHaveBeenCalled();
    expect(recover).not.toHaveBeenCalled();
  });

  it('a recovery that throws still lets SvelteKit render its error page', async () => {
    recover.mockImplementation(() => {
      throw new Error('storage gone');
    });

    await expect(
      handleClientError({ kind: 'unknown', error: new Error('x'), event })
    ).resolves.toBeUndefined();
  });
});
