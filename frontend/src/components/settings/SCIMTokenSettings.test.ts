/**
 * SCIM provisioning tokens. The plaintext token is shown once, right after creation, and is not
 * in the list afterwards; creating needs a name; revoking asks first and only offers itself on a
 * token that is still active.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en' })
);
vi.mock('$stores/toast');
vi.mock('$components/ui/CopyButton.svelte', async () => ({
  default: (await import('$testMocks/EmptyComponent.svelte')).default,
}));

const api = vi.hoisted(() => ({ list: vi.fn(), create: vi.fn(), revoke: vi.fn() }));
vi.mock('$lib/api/scimTokens', () => ({ ScimTokensApi: api }));

import SCIMTokenSettings from './SCIMTokenSettings.svelte';
import { toastStore } from '$stores/toast';
import type { ScimToken } from '$lib/api/scimTokens';
import { defined } from '$testMocks/defined';

const toast = vi.mocked(toastStore);

const token = (over: Partial<ScimToken> = {}): ScimToken =>
  ({
    uuid: 't1',
    name: 'Okta production',
    created_at: '2026-01-01T00:00:00Z',
    expires_at: null,
    last_used_at: null,
    revoked_at: null,
    ...over,
  }) as ScimToken;

beforeEach(() => {
  vi.clearAllMocks();
  api.list.mockResolvedValue([]);
});

describe('SCIMTokenSettings list', () => {
  it('shows the empty state when no token exists', async () => {
    render(SCIMTokenSettings);

    expect(await screen.findByText('No tokens yet')).toBeInTheDocument();
  });

  it('lists tokens with status, never-expires and never-used', async () => {
    api.list.mockResolvedValue([
      token(),
      token({ uuid: 't2', name: 'Old one', revoked_at: '2026-02-01T00:00:00Z' }),
    ]);
    render(SCIMTokenSettings);

    const active = (await screen.findByText('Okta production')).closest('tr')!;
    expect(within(active).getByText('Active')).toBeInTheDocument();
    expect(within(active).getAllByText('Never')).toHaveLength(2);
    const revoked = screen.getByText('Old one').closest('tr')!;
    expect(within(revoked).getByText('Revoked')).toBeInTheDocument();
    expect(within(revoked).queryByRole('button', { name: 'Revoke' })).toBeNull();
  });

  it('reports a failed load', async () => {
    api.list.mockRejectedValue({ response: { data: { detail: 'forbidden' } } });
    render(SCIMTokenSettings);

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('forbidden'));
  });
});

describe('SCIMTokenSettings create', () => {
  const openCreate = async () => {
    await screen.findByText('No tokens yet');
    await fireEvent.click(screen.getByRole('button', { name: 'Add token' }));
  };

  it('keeps Create disabled until a name is typed', async () => {
    render(SCIMTokenSettings);
    await openCreate();

    const create = await screen.findByRole('button', { name: 'Create' });
    expect(create).toBeDisabled();
    await fireEvent.input(screen.getByLabelText('Name'), { target: { value: '  ' } });
    expect(create).toBeDisabled();
    await fireEvent.input(screen.getByLabelText('Name'), { target: { value: 'Okta' } });
    expect(create).toBeEnabled();
  });

  it('shows the plaintext token once and not again after the dialog is closed', async () => {
    api.create.mockResolvedValue(token({ name: 'Okta', token: 'scim_SECRET_VALUE' } as never));
    api.list.mockResolvedValueOnce([]).mockResolvedValue([token({ name: 'Okta' })]);
    render(SCIMTokenSettings);
    await openCreate();

    await fireEvent.input(await screen.findByLabelText('Name'), { target: { value: ' Okta ' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Create' }));

    expect(await screen.findByText('scim_SECRET_VALUE')).toBeInTheDocument();
    expect(screen.getByText(/will not be shown again/)).toBeInTheDocument();
    expect(api.create).toHaveBeenCalledWith({ name: 'Okta', expires_at: null });

    await fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    await waitFor(() => expect(screen.queryByText('scim_SECRET_VALUE')).toBeNull());
    expect(document.body.textContent).not.toContain('scim_SECRET_VALUE');
    expect(screen.getByText('Okta')).toBeInTheDocument();
  });

  it('sends the optional expiry as an ISO timestamp', async () => {
    api.create.mockResolvedValue(token({ token: 'x' } as never));
    render(SCIMTokenSettings);
    await openCreate();

    await fireEvent.input(await screen.findByLabelText('Name'), { target: { value: 'Okta' } });
    await fireEvent.input(screen.getByLabelText('Expires (optional)'), {
      target: { value: '2030-05-06' },
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Create' }));

    await waitFor(() => expect(api.create).toHaveBeenCalled());
    expect(defined(api.create.mock.calls[0])[0].expires_at).toBe(
      new Date('2030-05-06').toISOString()
    );
  });

  it('reports a failed create and shows no token', async () => {
    api.create.mockRejectedValue({ response: { status: 500, data: {} } });
    render(SCIMTokenSettings);
    await openCreate();

    await fireEvent.input(await screen.findByLabelText('Name'), { target: { value: 'Okta' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Create' }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Could not create the token.'));
    expect(screen.queryByText(/will not be shown again/)).toBeNull();
  });
});

describe('SCIMTokenSettings revoke', () => {
  it('asks first, then revokes exactly that token and reloads', async () => {
    api.list
      .mockResolvedValueOnce([token(), token({ uuid: 't2', name: 'Second' })])
      .mockResolvedValue([token({ uuid: 't2', name: 'Second' })]);
    api.revoke.mockResolvedValue(undefined);
    render(SCIMTokenSettings);
    await screen.findByText('Okta production');

    await fireEvent.click(defined(screen.getAllByRole('button', { name: 'Revoke' })[0]));
    expect(api.revoke).not.toHaveBeenCalled();
    expect(await screen.findByText(/Revoke the token "Okta production"/)).toBeInTheDocument();
    await fireEvent.click(screen.getByTestId('confirm-dialog-confirm'));

    await waitFor(() => expect(api.revoke).toHaveBeenCalledWith('t1'));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Token revoked'));
    await waitFor(() => expect(screen.queryByText('Okta production')).toBeNull());
  });

  it('cancelling revokes nothing', async () => {
    api.list.mockResolvedValue([token()]);
    render(SCIMTokenSettings);
    await screen.findByText('Okta production');

    await fireEvent.click(screen.getByRole('button', { name: 'Revoke' }));
    await fireEvent.click(await screen.findByTestId('confirm-dialog-cancel'));

    expect(api.revoke).not.toHaveBeenCalled();
  });

  it('reports a failed revoke', async () => {
    api.list.mockResolvedValue([token()]);
    api.revoke.mockRejectedValue({ response: { status: 500, data: {} } });
    render(SCIMTokenSettings);
    await screen.findByText('Okta production');

    await fireEvent.click(screen.getByRole('button', { name: 'Revoke' }));
    await fireEvent.click(await screen.findByTestId('confirm-dialog-confirm'));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Could not revoke the token.'));
    expect(toast.success).not.toHaveBeenCalled();
  });
});
