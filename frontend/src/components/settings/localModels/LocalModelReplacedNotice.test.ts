import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';

const api = vi.hoisted(() => ({ dismissLocalModelReplacement: vi.fn() }));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn() }));

vi.mock('$lib/api/asrSettings', () => ({ ASRSettingsApi: api }));
vi.mock('$stores/app/toast', () => ({ toastStore: toast }));
vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import LocalModelReplacedNotice from './LocalModelReplacedNotice.svelte';

beforeEach(() => {
  vi.clearAllMocks();
  api.dismissLocalModelReplacement.mockResolvedValue(undefined);
});

describe('LocalModelReplacedNotice', () => {
  it('names the replaced and the running model and is dismissed once', async () => {
    const dismissed = vi.fn();
    render(LocalModelReplacedNotice, {
      props: {
        replacement: { replaced_model: 'medium', source: 'upgrade' },
        activeModel: 'Large V3 Turbo',
        canDismiss: true,
      },
      events: { dismissed },
    });
    const notice = screen.getByTestId('local-model-replaced-notice');
    expect(notice.textContent).toContain('medium');
    expect(notice.textContent).toContain('Large V3 Turbo');

    await fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));

    await waitFor(() => expect(dismissed).toHaveBeenCalledTimes(1));
    expect(api.dismissLocalModelReplacement).toHaveBeenCalledTimes(1);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('offers no dismiss to an admin who may not change the model', () => {
    render(LocalModelReplacedNotice, {
      props: {
        replacement: { replaced_model: 'medium', source: 'upgrade' },
        activeModel: 'Large V3 Turbo',
        canDismiss: false,
      },
    });
    expect(screen.getByTestId('local-model-replaced-notice').textContent).toContain('medium');
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('cannot be dismissed while the server configuration still names the model', () => {
    render(LocalModelReplacedNotice, {
      props: {
        replacement: { replaced_model: 'small', source: 'configuration' },
        activeModel: 'Large V3 Turbo',
        canDismiss: true,
      },
    });
    expect(screen.getByTestId('local-model-replaced-notice').textContent).toContain(
      'server configuration'
    );
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('says so when the dismissal fails and keeps the notice', async () => {
    api.dismissLocalModelReplacement.mockRejectedValue(new Error('down'));
    const dismissed = vi.fn();
    render(LocalModelReplacedNotice, {
      props: {
        replacement: { replaced_model: 'medium', source: 'upgrade' },
        activeModel: 'Large V3 Turbo',
        canDismiss: true,
      },
      events: { dismissed },
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(dismissed).not.toHaveBeenCalled();
  });
});
