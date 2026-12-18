import { describe, it, expect, beforeAll, vi, beforeEach } from 'vitest';
import { initI18n } from '$lib/i18n';
import { getErrorMessage, withAsync } from './apiError';

const toastWarning = vi.fn();
const toastError = vi.fn();
vi.mock('$stores/app/toast', () => ({
  toastStore: {
    warning: (...args: unknown[]) => toastWarning(...args),
    error: (...args: unknown[]) => toastError(...args),
  },
}));
vi.mock('$stores/auth/auth', () => ({
  readAccountLifecycle: () => null,
}));

// The default fallback is translated, so the locale bundle must be registered before asserting
// on it, otherwise `t` returns the raw dot-notation key. Once per file: a second `initI18n`
// resets i18next's resources and leaves every later lookup returning keys.
beforeAll(async () => {
  await initI18n('en');
});

describe('getErrorMessage', () => {
  it('translates a support-access refusal instead of showing the server English sentence', () => {
    const error = {
      response: {
        status: 403,
        data: {
          detail: {
            code: 'support_grant_action_not_permitted',
            message: 'This action is not available under a support access grant.',
          },
        },
      },
    };

    expect(getErrorMessage(error)).toBe('This action is not available during a support session.');
  });

  it('prefers the FastAPI response.data.detail', () => {
    expect(getErrorMessage({ response: { data: { detail: 'Not authorized' } } })).toBe(
      'Not authorized'
    );
  });
  it('extracts the msg from a FastAPI 422 validation-error array detail', () => {
    expect(
      getErrorMessage({
        response: { data: { detail: [{ msg: 'field required' }] } },
      })
    ).toBe('field required');
  });
  it('joins multiple validation-error messages from an array detail', () => {
    expect(
      getErrorMessage({
        response: {
          data: { detail: [{ msg: 'field required' }, { msg: 'must be positive' }] },
        },
      })
    ).toBe('field required. must be positive');
  });
  it('still returns the object-shaped detail.message (account-lifecycle refusals)', () => {
    expect(
      getErrorMessage({
        response: {
          data: { detail: { code: 'account_expired', message: 'Your account has expired.' } },
        },
      })
    ).toBe('Your account has expired.');
  });
  describe('a legal hold refusal (issue #1276)', () => {
    const refusal = (held_by: string[]) => ({
      response: {
        status: 409,
        data: {
          detail: {
            error: 'FILE_UNDER_LEGAL_HOLD',
            message: 'refused: the file is under an active legal hold',
            held_by,
          },
        },
      },
    });

    it('says who holds it, in the active locale, not the server English', () => {
      expect(getErrorMessage(refusal(['organization']))).toContain(
        'administrator of your organization'
      );
      expect(getErrorMessage(refusal(['platform']))).toContain('service operator');
      expect(getErrorMessage(refusal(['platform', 'organization']))).toContain(
        'your organization and by the service operator'
      );
    });

    it('does not depend on the order the server lists the authorities in', () => {
      expect(getErrorMessage(refusal(['platform', 'organization']))).toBe(
        getErrorMessage(refusal(['organization', 'platform']))
      );
    });

    it('falls back to the server sentence when held_by is not one it knows', () => {
      expect(getErrorMessage(refusal(['somebody-new']))).toBe(
        'refused: the file is under an active legal hold'
      );
    });

    it('leaves another 409 object detail alone', () => {
      expect(
        getErrorMessage({
          response: { data: { detail: { error: 'FILE_NOT_SAFE_TO_DELETE', message: 'busy' } } },
        })
      ).toBe('busy');
    });
  });

  describe('a legal processing gate refusal', () => {
    const refusal = (code: string) => ({
      response: {
        status: 403,
        data: { detail: { code, documents: ['opentranscribe-terms-of-use'] } },
      },
    });

    it('translates each stable code to its sentence', () => {
      expect(getErrorMessage(refusal('legal_acceptance_required'))).toContain(
        'accepts the required legal documents'
      );
      expect(getErrorMessage(refusal('legal_document_unavailable'))).toContain('not available');
      expect(getErrorMessage(refusal('legal_gate_unavailable'))).toContain('could not be checked');
    });

    it('leaves an unrelated object code to the generic path', () => {
      expect(
        getErrorMessage({
          response: { data: { detail: { code: 'policy_locked', message: 'locked' } } },
        })
      ).toBe('locked');
    });
  });

  it('falls back to response.data.message', () => {
    expect(getErrorMessage({ response: { data: { message: 'Bad request' } } })).toBe('Bad request');
  });
  it('falls back to error.message', () => {
    expect(getErrorMessage(new Error('boom'))).toBe('boom');
  });
  it('uses the fallback when nothing usable', () => {
    expect(getErrorMessage({}, 'Default msg')).toBe('Default msg');
    expect(getErrorMessage(null)).toBe('Something went wrong');
  });
  it('ignores empty/whitespace detail', () => {
    expect(
      getErrorMessage({ response: { data: { detail: '   ' } }, message: 'fallback-msg' })
    ).toBe('fallback-msg');
  });
});

describe('getErrorMessage: a refusal with a stable code the client translates', () => {
  const coded = (code: string) => ({
    response: { status: 400, data: { detail: { code, message: 'SERVER ENGLISH' } } },
  });

  it('says an invalid invitation link in the UI language, not the server sentence', () => {
    expect(getErrorMessage(coded('invitation_invalid'))).toBe(
      'This invitation link is invalid, expired, or has already been used.'
    );
  });

  it('says an invalid verification link in the UI language', () => {
    expect(getErrorMessage(coded('verification_link_invalid'))).toBe(
      'This verification link is invalid or has expired.'
    );
  });

  it('says a summary already being generated in the UI language (409 summary_in_progress)', () => {
    expect(getErrorMessage(coded('summary_in_progress'))).toBe(
      'A summary is already being generated for this file.'
    );
  });

  it('keeps the server message for a code it does not know', () => {
    expect(getErrorMessage(coded('some_new_code'))).toBe('SERVER ENGLISH');
    expect(getErrorMessage(coded('constructor'))).toBe('SERVER ENGLISH');
  });
});

describe("getErrorMessage: axios's own English transport text", () => {
  const axiosError = (code: string, message: string, response?: unknown) => ({
    isAxiosError: true,
    code,
    message,
    response,
  });

  it('never reaches the user: a bare 500 shows the translated fallback', () => {
    expect(
      getErrorMessage(
        axiosError('ERR_BAD_RESPONSE', 'Request failed with status code 500', {
          status: 500,
          data: {},
        }),
        'Could not load the list'
      )
    ).toBe('Could not load the list');
  });

  it('turns an unreachable server into the translated network sentence', () => {
    expect(getErrorMessage(axiosError('ERR_NETWORK', 'Network Error'), 'fallback')).toBe(
      'Cannot reach the server. Check your connection and try again.'
    );
  });

  it('still prefers what the server said over either', () => {
    expect(
      getErrorMessage(
        axiosError('ERR_BAD_REQUEST', 'Request failed with status code 400', {
          status: 400,
          data: { detail: 'Name already taken' },
        }),
        'fallback'
      )
    ).toBe('Name already taken');
  });
});

describe('handleApiError — 429 wait hint (issue #788)', () => {
  beforeEach(() => {
    toastWarning.mockClear();
    toastError.mockClear();
  });

  it('routes a 429 with a known retryAfterSeconds through toastStore.warning with the hint', async () => {
    const { handleApiError } = await import('./apiError');
    const error = {
      response: { status: 429, data: { detail: 'Too many requests.' } },
      retryAfterSeconds: 12,
    };

    const message = handleApiError(error);

    expect(message).toBe('Too many requests.');
    expect(toastWarning).toHaveBeenCalledWith('Too many requests.', undefined, {
      retryAfterSeconds: 12,
    });
    expect(toastError).not.toHaveBeenCalled();
  });

  it('falls back to toastStore.error for a 429 with no retryAfterSeconds', async () => {
    // Absent/unparseable Retry-After must degrade to the ordinary error toast,
    // never show a hint with a missing or NaN wait time.
    const { handleApiError } = await import('./apiError');
    const error = { response: { status: 429, data: { detail: 'Too many requests.' } } };

    handleApiError(error);

    expect(toastError).toHaveBeenCalledWith('Too many requests.');
    expect(toastWarning).not.toHaveBeenCalled();
  });

  it('uses toastStore.error for a non-429 status even if retryAfterSeconds is somehow present', async () => {
    const { handleApiError } = await import('./apiError');
    const error = {
      response: { status: 500, data: { detail: 'Server error.' } },
      retryAfterSeconds: 12,
    };

    handleApiError(error);

    expect(toastError).toHaveBeenCalledWith('Server error.');
    expect(toastWarning).not.toHaveBeenCalled();
  });

  it('is silent when opts.silent is set, even for a 429', async () => {
    const { handleApiError } = await import('./apiError');
    const error = {
      response: { status: 429, data: { detail: 'Too many requests.' } },
      retryAfterSeconds: 12,
    };

    handleApiError(error, undefined, { silent: true });

    expect(toastWarning).not.toHaveBeenCalled();
    expect(toastError).not.toHaveBeenCalled();
  });
});

describe('withAsync', () => {
  it('returns the result on success', async () => {
    const r = await withAsync(async () => 42, { errorMsg: 'fail' });
    expect(r).toBe(42);
  });
  it('returns undefined and swallows on failure', async () => {
    const r = await withAsync(
      async () => {
        throw new Error('nope');
      },
      { errorMsg: 'fail', silent: true }
    );
    expect(r).toBeUndefined();
  });
  it('runs onFinally on both paths', async () => {
    let calls = 0;
    await withAsync(async () => 1, { errorMsg: 'x', onFinally: () => calls++ });
    await withAsync(
      async () => {
        throw new Error('e');
      },
      { errorMsg: 'x', silent: true, onFinally: () => calls++ }
    );
    expect(calls).toBe(2);
  });
});

describe('searchSyntaxErrorKey', () => {
  const refusal = (status: number, code: unknown) => ({
    response: { status, data: { detail: { code, operator: 'date' } } },
  });

  it('maps a 400 with a known operator code to its i18n key', async () => {
    const { searchSyntaxErrorKey } = await import('./apiError');
    expect(searchSyntaxErrorKey(refusal(400, 'search.syntax.invalid_date'))).toBe(
      'search.syntax.invalid_date'
    );
  });

  it('ignores other statuses, unknown codes and plain-string details', async () => {
    const { searchSyntaxErrorKey } = await import('./apiError');
    expect(searchSyntaxErrorKey(refusal(500, 'search.syntax.invalid_date'))).toBeUndefined();
    expect(searchSyntaxErrorKey(refusal(400, 'search.syntax.nope'))).toBeUndefined();
    expect(
      searchSyntaxErrorKey({ response: { status: 400, data: { detail: 'bad' } } })
    ).toBeUndefined();
  });
});
