/**
 * Trusted-header (reverse proxy) settings. The panel defaults to the safe values (off, header
 * privilege off, just-in-time provisioning on), never sends the stored shared secret back unless
 * the admin typed a new one, says permanently when the role header is empty, and tells the
 * parent about edits and saves.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: null })
);

import ProxySettings from './ProxySettings.svelte';
import { defined } from '$testMocks/defined';

const saveButton = () => screen.getByRole('button', { name: 'Save Configuration' });

function mount(props: Record<string, unknown> = {}) {
  const save = vi.fn();
  const change = vi.fn();
  render(ProxySettings, { props, events: { save, change } } as never);
  return { save, change };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('ProxySettings', () => {
  it('saves the safe defaults for an empty config', async () => {
    const { save } = mount({ config: {} });

    await fireEvent.click(saveButton());

    expect(defined(save.mock.calls[0])[0].detail).toEqual({
      proxy_enabled: false,
      proxy_trusted_proxies: '',
      proxy_email_header: 'X-Forwarded-Email',
      proxy_name_header: 'X-Forwarded-User',
      proxy_groups_header: '',
      proxy_groups_separator: ',',
      proxy_role_header: '',
      proxy_allowed_domains: '',
      proxy_jit_provisioning: true,
    });
  });

  it('keeps the fields disabled until the proxy login is enabled', async () => {
    mount({ config: { proxy_enabled: false } });

    expect(screen.getByLabelText('Trusted Proxies')).toBeDisabled();
    await fireEvent.click(
      screen.getByLabelText('Enable Trusted-Header (Reverse Proxy) Authentication')
    );

    expect(screen.getByLabelText('Trusted Proxies')).toBeEnabled();
  });

  it('never sends the shared secret unless one was typed', async () => {
    const { save } = mount({ config: { proxy_enabled: true }, sharedSecretIsSet: true });

    const secret = screen.getByLabelText('Shared Secret') as HTMLInputElement;
    expect(secret.placeholder).toBe('Leave blank to keep the current secret');
    await fireEvent.click(saveButton());

    expect(defined(save.mock.calls[0])[0].detail).not.toHaveProperty('proxy_shared_secret');
  });

  it('sends a typed shared secret and keeps it hidden until Show is pressed', async () => {
    const { save } = mount({ config: { proxy_enabled: true } });

    const secret = screen.getByLabelText('Shared Secret') as HTMLInputElement;
    expect(secret.type).toBe('password');
    await fireEvent.input(secret, { target: { value: 's3cret' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Show' }));
    expect(secret.type).toBe('text');
    await fireEvent.click(saveButton());

    expect(defined(save.mock.calls[0])[0].detail.proxy_shared_secret).toBe('s3cret');
  });

  it('treats a stored (null) secret as set when the backend flag is absent', () => {
    mount({ config: { proxy_enabled: true, proxy_shared_secret: null } });

    expect((screen.getByLabelText('Shared Secret') as HTMLInputElement).placeholder).toBe(
      'Leave blank to keep the current secret'
    );
  });

  it('states that header privilege is off while the role header is empty, and stops once one is set', async () => {
    mount({ config: { proxy_enabled: true } });

    expect(screen.getByText(/No role header is configured/)).toBeInTheDocument();
    await fireEvent.input(screen.getByLabelText('Role Header'), { target: { value: 'X-Role' } });

    expect(screen.queryByText(/No role header is configured/)).toBeNull();
  });

  it('puts edits into the saved payload and reports the change', async () => {
    const { save, change } = mount({ config: { proxy_enabled: true } });

    await fireEvent.input(screen.getByLabelText('Trusted Proxies'), {
      target: { value: '203.0.113.5/32' },
    });
    await fireEvent.input(screen.getByLabelText('Allowed Email Domains'), {
      target: { value: 'example.com' },
    });
    await fireEvent.click(screen.getByLabelText('Allow just-in-time account provisioning'));
    await fireEvent.click(saveButton());

    expect(change).toHaveBeenCalled();
    const sent = defined(save.mock.calls[0])[0].detail;
    expect(sent.proxy_trusted_proxies).toBe('203.0.113.5/32');
    expect(sent.proxy_allowed_domains).toBe('example.com');
    expect(sent.proxy_jit_provisioning).toBe(false);
  });

  it('shows the stored values instead of the defaults', async () => {
    const { save } = mount({
      config: { proxy_enabled: true, proxy_email_header: 'X-Mail', proxy_groups_separator: ';' },
    });

    await fireEvent.click(saveButton());

    const sent = defined(save.mock.calls[0])[0].detail;
    expect(sent.proxy_email_header).toBe('X-Mail');
    expect(sent.proxy_groups_separator).toBe(';');
  });
});
