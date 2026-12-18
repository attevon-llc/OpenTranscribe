import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);
vi.mock('$lib/axios', async () => (await import('$testMocks/serviceMocks')).axiosInstanceMock());

import axiosInstance from '$lib/axios';
import ServiceTokenSettings from './ServiceTokenSettings.svelte';

const get = vi.mocked(axiosInstance.get);
const post = vi.mocked(axiosInstance.post);
const del = vi.mocked(axiosInstance.delete);

const SECRET = `otst_${'0123456789abcdef'.repeat(2)}_${'x'.repeat(43)}`;

const account = {
  uuid: 'acc-1',
  name: 'Ingest bot',
  is_active: true,
  created_at: '2026-01-01T00:00:00Z',
  active_token_count: 1,
  last_used_at: null,
};

function token(overrides: Record<string, unknown> = {}) {
  return {
    uuid: 'tok-1',
    name: 'nightly',
    scopes: ['media:submit'],
    created_at: '2026-01-01T00:00:00Z',
    expires_at: '2026-04-01T00:00:00Z',
    last_used_at: null,
    revoked_at: null,
    rate_limit_per_minute: 120,
    max_concurrent_jobs: 2,
    display_status: 'active',
    replaced_by_uuid: null,
    ...overrides,
  };
}

function mockGets(tokens: unknown[]) {
  get.mockImplementation(async (url: string) => {
    if (url.endsWith('/tokens')) return { data: { items: tokens, next_cursor: null } } as never;
    return { data: { items: [account], next_cursor: null } } as never;
  });
}

async function openAccount() {
  render(ServiceTokenSettings);
  await fireEvent.click(await screen.findByText('Ingest bot'));
}

describe('ServiceTokenSettings', () => {
  beforeEach(() => vi.clearAllMocks());

  it('shows a rotated token as rotated and offers no actions on it', async () => {
    mockGets([token({ display_status: 'rotated', replaced_by_uuid: 'tok-2' })]);
    await openAccount();

    expect(await screen.findByText('settings.serviceTokens.statusRotated')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'settings.serviceTokens.revoke' })).toBeNull();
  });

  it('reveals the secret once after create and never again after closing', async () => {
    mockGets([]);
    post.mockResolvedValue({ data: { ...token(), token: SECRET } } as never);
    await openAccount();

    await fireEvent.click(
      await screen.findByRole('button', { name: 'settings.serviceTokens.addToken' })
    );
    await fireEvent.input(screen.getByLabelText('settings.serviceTokens.tokenName'), {
      target: { value: 'nightly' },
    });
    await fireEvent.click(screen.getByLabelText(/settings.serviceTokens.scopeMediaSubmit/));
    await fireEvent.click(screen.getByRole('button', { name: 'settings.serviceTokens.create' }));

    expect(await screen.findAllByText(SECRET)).not.toHaveLength(0);
    expect(post).toHaveBeenCalledWith(
      '/admin/service-accounts/acc-1/tokens',
      expect.objectContaining({ name: 'nightly', scopes: ['media:submit'] })
    );

    mockGets([token()]);
    await fireEvent.click(screen.getByRole('button', { name: 'common.close' }));
    await waitFor(() => expect(screen.queryByText(SECRET)).toBeNull());
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('rotates with the chosen grace period and reveals the new secret', async () => {
    mockGets([token()]);
    post.mockResolvedValue({ data: { ...token({ uuid: 'tok-2' }), token: SECRET } } as never);
    await openAccount();

    await fireEvent.click(
      await screen.findByRole('button', { name: 'settings.serviceTokens.rotate' })
    );
    await fireEvent.change(screen.getByLabelText('settings.serviceTokens.rotateGrace'), {
      target: { value: '0' },
    });
    const buttons = screen.getAllByRole('button', { name: 'settings.serviceTokens.rotate' });
    const confirm = buttons.at(-1);
    if (!confirm) throw new Error('rotate confirm button not rendered');
    await fireEvent.click(confirm);

    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/admin/service-accounts/acc-1/tokens/tok-1/rotate',
        expect.objectContaining({ grace_period_hours: 0 })
      )
    );
    expect((await screen.findAllByText(SECRET)).length).toBeGreaterThan(0);
  });

  it('revokes after confirmation', async () => {
    mockGets([token()]);
    del.mockResolvedValue({ data: token({ display_status: 'revoked' }) } as never);
    await openAccount();

    await fireEvent.click(
      await screen.findByRole('button', { name: 'settings.serviceTokens.revoke' })
    );
    const confirm = (
      await screen.findAllByRole('button', { name: 'settings.serviceTokens.revoke' })
    ).pop()!;
    await fireEvent.click(confirm);

    await waitFor(() =>
      expect(del).toHaveBeenCalledWith('/admin/service-accounts/acc-1/tokens/tok-1')
    );
  });

  it('cannot create a token without a scope', async () => {
    mockGets([]);
    await openAccount();
    await fireEvent.click(
      await screen.findByRole('button', { name: 'settings.serviceTokens.addToken' })
    );
    await fireEvent.input(screen.getByLabelText('settings.serviceTokens.tokenName'), {
      target: { value: 'x' },
    });
    expect(screen.getByRole('button', { name: 'settings.serviceTokens.create' })).toBeDisabled();
  });
});
