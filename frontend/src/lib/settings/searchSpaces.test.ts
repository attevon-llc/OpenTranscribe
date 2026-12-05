import { describe, it, expect } from 'vitest';
import en from '$lib/i18n/locales/en.json';
import type { SpaceRun } from '$lib/api/searchSpaces';
import { isOpenRun, moveErrorMessage, runStateLabel } from './searchSpaces';

const t = (key: string) => (en as Record<string, string>)[key] ?? `MISSING ${key}`;

const conflict = (reason: string) => ({ response: { status: 409, data: { detail: { reason } } } });

describe('moveErrorMessage', () => {
  it.each([
    'unknown_model',
    'not_allowed',
    'not_served',
    'too_many_spaces',
    'provider_not_remote',
    'same_space',
    'move_open',
    'run_in_progress',
    'disk_short',
    'no_tenant_space',
    'not_in_window',
    'source_unavailable',
    'tenant_changed',
    'not_cancellable',
    'not_a_move',
  ])("says a %s refusal in the interface language, not in the server's English", (reason) => {
    const message = moveErrorMessage(conflict(reason), t, 'fallback');
    expect(message).not.toMatch(/^MISSING/);
    expect(message).not.toBe('fallback');
  });

  it('falls back for an untyped failure and for a refusal this build does not know', () => {
    expect(moveErrorMessage({}, t, 'fallback')).toBe('fallback');
    expect(moveErrorMessage(conflict('brand_new_reason'), t, 'fallback')).toBe('fallback');
  });

  it('does not read a reason off a non-409', () => {
    const error = { response: { status: 500, data: { detail: { reason: 'disk_short' } } } };
    expect(moveErrorMessage(error, t, 'fallback')).toBe('fallback');
  });
});

describe('run states', () => {
  const run = (state: string) => ({ state }) as SpaceRun;

  it('treats a move that is building, switching, done-but-retained or rolling back as open', () => {
    for (const s of ['building', 'swapping', 'swapped', 'rolling_back']) {
      expect(isOpenRun(run(s))).toBe(true);
    }
    for (const s of ['failed', 'cancelled', 'rolled_back', 'retired']) {
      expect(isOpenRun(run(s))).toBe(false);
    }
  });

  it('labels a known state and shows an unknown one as it came', () => {
    expect(runStateLabel(t, 'failed')).toBe('Failed');
    expect(runStateLabel(t, 'something_new')).toBe('something_new');
  });
});
