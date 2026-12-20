/**
 * Tokens of one service account. The secret leaves the component once, through `onSecret`, and
 * is never written into the table; creating needs a name and a scope; rotate and revoke are
 * offered only for a token that can still be used; revoking asks first.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en' })
);
vi.mock('$stores/toast');

const api = vi.hoisted(() => ({
  listTokens: vi.fn(),
  createToken: vi.fn(),
  rotateToken: vi.fn(),
  revokeToken: vi.fn(),
}));
vi.mock('$lib/api/serviceTokens', () => ({ ServiceAccountsApi: api }));

import ServiceAccountTokens from './ServiceAccountTokens.svelte';
import { toastStore } from '$stores/toast';
import type { ServiceAccount, ServiceToken } from '$lib/api/serviceTokens';
import { defined } from '$testMocks/defined';

const toast = vi.mocked(toastStore);

const account = { uuid: 'acct-1', name: 'CI', is_active: true } as unknown as ServiceAccount;

const token = (over: Partial<ServiceToken> = {}): ServiceToken =>
  ({
    uuid: 't1',
    name: 'deploy',
    scopes: ['media:submit'],
    display_status: 'active',
    expires_at: '2027-01-01T00:00:00Z',
    last_used_at: null,
    ...over,
  }) as ServiceToken;

function mount(over: Record<string, unknown> = {}) {
  const onSecret = vi.fn();
  const onChanged = vi.fn();
  render(ServiceAccountTokens, { account, onSecret, onChanged, ...over });
  return { onSecret, onChanged };
}

beforeEach(() => {
  vi.clearAllMocks();
  api.listTokens.mockResolvedValue({ items: [token()], next_cursor: null });
});

describe('ServiceAccountTokens list', () => {
  it('lists the tokens with scope, status and never-used', async () => {
    mount();

    const row = (await screen.findByText('deploy')).closest('tr')!;
    expect(within(row).getByText('media:submit')).toBeInTheDocument();
    expect(within(row).getByText('Active')).toBeInTheDocument();
    expect(within(row).getByText('Never')).toBeInTheDocument();
    expect(api.listTokens).toHaveBeenCalledWith('acct-1', null);
  });

  it('offers rotate and revoke only for a usable token', async () => {
    api.listTokens.mockResolvedValue({
      items: [
        token(),
        token({ uuid: 't2', name: 'old', display_status: 'revoked' }),
        token({ uuid: 't3', name: 'gone', display_status: 'expired' }),
      ],
      next_cursor: null,
    });
    mount();
    await screen.findByText('deploy');

    expect(screen.getAllByRole('button', { name: 'Revoke' })).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: 'Rotate' })).toHaveLength(1);
  });

  it('pages: Load more appends with the cursor and goes away at the end', async () => {
    api.listTokens
      .mockResolvedValueOnce({ items: [token()], next_cursor: 'c2' })
      .mockResolvedValueOnce({ items: [token({ uuid: 't9', name: 'second' })], next_cursor: null });
    mount();
    await screen.findByText('deploy');

    await fireEvent.click(screen.getByRole('button', { name: 'Load more' }));

    expect(await screen.findByText('second')).toBeInTheDocument();
    expect(screen.getByText('deploy')).toBeInTheDocument();
    expect(api.listTokens).toHaveBeenLastCalledWith('acct-1', 'c2');
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull();
  });

  it('reports a failed load', async () => {
    api.listTokens.mockRejectedValue({ response: { data: { detail: 'denied' } } });
    mount();

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('denied'));
  });

  it('disables Add token for an inactive account', async () => {
    mount({ account: { ...account, is_active: false } });
    await screen.findByText('deploy');

    expect(screen.getByRole('button', { name: 'Add token' })).toBeDisabled();
  });
});

describe('ServiceAccountTokens create', () => {
  const fillAndCreate = async () => {
    await screen.findByText('deploy');
    await fireEvent.click(screen.getByRole('button', { name: 'Add token' }));
    const create = await screen.findByRole('button', { name: 'Create' });
    return create;
  };

  it('needs a name and at least one scope', async () => {
    mount();
    const create = await fillAndCreate();
    expect(create).toBeDisabled();

    await fireEvent.input(screen.getByLabelText('Token name'), { target: { value: 'ci' } });
    expect(create).toBeDisabled();
    await fireEvent.click(screen.getByLabelText(/Submit media/));
    expect(create).toBeEnabled();
  });

  it('hands the secret to the parent once and does not put it in the page', async () => {
    api.createToken.mockResolvedValue({ ...token({ uuid: 't5', name: 'ci' }), token: 'sa_SECRET' });
    const { onSecret, onChanged } = mount();
    await fillAndCreate();

    await fireEvent.input(screen.getByLabelText('Token name'), { target: { value: ' ci ' } });
    await fireEvent.click(screen.getByLabelText(/Submit media/));
    await fireEvent.click(screen.getByRole('button', { name: 'Create' }));

    await waitFor(() => expect(onSecret).toHaveBeenCalledWith('sa_SECRET'));
    expect(onSecret).toHaveBeenCalledTimes(1);
    expect(defined(api.createToken.mock.calls[0])[1]).toMatchObject({
      name: 'ci',
      scopes: ['media:submit'],
      expires_in_days: 90,
    });
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(document.body.textContent).not.toContain('sa_SECRET');
  });

  it('reports a failed create and does not hand over a secret', async () => {
    api.createToken.mockRejectedValue({ response: { status: 500, data: {} } });
    const { onSecret } = mount();
    await fillAndCreate();

    await fireEvent.input(screen.getByLabelText('Token name'), { target: { value: 'ci' } });
    await fireEvent.click(screen.getByLabelText(/Submit media/));
    await fireEvent.click(screen.getByRole('button', { name: 'Create' }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Could not create the token.'));
    expect(onSecret).not.toHaveBeenCalled();
  });
});

describe('ServiceAccountTokens rotate and revoke', () => {
  it('rotate sends the grace period and expiry for that token and hands over the new secret', async () => {
    api.rotateToken.mockResolvedValue({ ...token({ uuid: 't7' }), token: 'sa_NEW' });
    const { onSecret } = mount();
    await screen.findByText('deploy');

    await fireEvent.click(screen.getByRole('button', { name: 'Rotate' }));
    const dialog = await screen.findByRole('dialog');
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Rotate' }));

    await waitFor(() =>
      expect(api.rotateToken).toHaveBeenCalledWith('acct-1', 't1', {
        grace_period_hours: 24,
        expires_in_days: 90,
      })
    );
    await waitFor(() => expect(onSecret).toHaveBeenCalledWith('sa_NEW'));
    expect(toast.success).toHaveBeenCalledWith('Token rotated');
  });

  it('revoke asks first and then revokes exactly that token', async () => {
    api.revokeToken.mockResolvedValue(undefined);
    const { onChanged } = mount();
    await screen.findByText('deploy');

    await fireEvent.click(screen.getByRole('button', { name: 'Revoke' }));
    expect(api.revokeToken).not.toHaveBeenCalled();
    expect(await screen.findByText(/Revoke the token "deploy"/)).toBeInTheDocument();
    await fireEvent.click(screen.getByTestId('confirm-dialog-confirm'));

    await waitFor(() => expect(api.revokeToken).toHaveBeenCalledWith('acct-1', 't1'));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Token revoked'));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });

  it('cancelling the revoke confirmation revokes nothing', async () => {
    mount();
    await screen.findByText('deploy');

    await fireEvent.click(screen.getByRole('button', { name: 'Revoke' }));
    await fireEvent.click(await screen.findByTestId('confirm-dialog-cancel'));

    expect(api.revokeToken).not.toHaveBeenCalled();
  });

  it('reports a failed revoke', async () => {
    api.revokeToken.mockRejectedValue({ response: { status: 500, data: {} } });
    mount();
    await screen.findByText('deploy');

    await fireEvent.click(screen.getByRole('button', { name: 'Revoke' }));
    await fireEvent.click(await screen.findByTestId('confirm-dialog-confirm'));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Could not revoke the token.'));
    expect(toast.success).not.toHaveBeenCalled();
  });
});
