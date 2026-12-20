/**
 * SAML settings form. The component never holds the stored SP private key: it sends one only
 * when the admin typed it, so a save can never write a placeholder over the real secret. It also
 * warns when the allow-list is empty (everyone the IdP authenticates is admitted) and reports a
 * metadata-URL copy that failed.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: null })
);
vi.mock('$stores/toast');

const clip = vi.hoisted(() => ({ copyToClipboard: vi.fn() }));
vi.mock('$lib/utils/clipboard', () => clip);

import SAMLSettings from './SAMLSettings.svelte';
import { toastStore } from '$stores/toast';
import { defined } from '$testMocks/defined';

const toast = vi.mocked(toastStore);

const saveButton = () => screen.getByRole('button', { name: 'Save Configuration' });

beforeEach(() => {
  vi.clearAllMocks();
});

/** The form emits `save`/`change` as legacy component events; `events` is the Svelte 5 hook for them. */
function mount(props: Record<string, unknown> = {}) {
  const save = vi.fn((e: CustomEvent) => e.detail);
  const change = vi.fn();
  render(SAMLSettings, { props, events: { save, change } } as never);
  return { save, change };
}

describe('SAMLSettings', () => {
  it('disables the fields until SAML is enabled', async () => {
    mount({ config: { saml_enabled: false } });

    expect(screen.getByLabelText('SP Entity ID')).toBeDisabled();

    await fireEvent.click(screen.getByLabelText('Enable SAML 2.0 Authentication'));

    expect(screen.getByLabelText('SP Entity ID')).toBeEnabled();
  });

  it('never submits the private key unless one was typed', async () => {
    const { save } = mount({
      config: { saml_enabled: true, saml_sp_entity_id: 'https://sp.example.com/meta' },
      privateKeyIsSet: true,
    });

    await fireEvent.click(saveButton());

    expect(save).toHaveBeenCalledTimes(1);
    const payload = defined(save.mock.calls[0])[0].detail;
    expect(payload).not.toHaveProperty('saml_sp_private_key');
    expect(payload.saml_sp_entity_id).toBe('https://sp.example.com/meta');
    expect(payload.saml_enabled).toBe(true);
  });

  it('submits a typed private key and shows the keep-current placeholder when one is stored', async () => {
    const { save } = mount({ config: { saml_enabled: true }, privateKeyIsSet: true });

    const key = screen.getByLabelText('SP Private Key') as HTMLInputElement;
    expect(key.placeholder).toBe('Leave blank to keep the current key');
    expect(key.type).toBe('password');
    await fireEvent.input(key, { target: { value: 'PRIVATE-KEY-PEM' } });
    await fireEvent.click(saveButton());

    expect(defined(save.mock.calls[0])[0].detail.saml_sp_private_key).toBe('PRIVATE-KEY-PEM');
  });

  it('reveals the typed private key only on request', async () => {
    mount({ config: { saml_enabled: true } });

    const key = screen.getByLabelText('SP Private Key') as HTMLInputElement;
    expect(key.type).toBe('password');
    await fireEvent.click(screen.getByRole('button', { name: 'Show' }));

    expect(key.type).toBe('text');
  });

  it('warns while the allowed-groups list is empty and drops the warning once a group is set', async () => {
    mount({ config: { saml_enabled: true, saml_allowed_groups: '' } });

    expect(screen.getByRole('status')).toHaveTextContent('everyone your identity provider');
    await fireEvent.input(screen.getByLabelText('Allowed groups'), {
      target: { value: 'staff' },
    });

    await waitFor(() => expect(screen.queryByRole('status')).toBeNull());
  });

  it('reports an edit to the parent so it can mark the section dirty', async () => {
    const { change } = mount({ config: { saml_enabled: true } });

    await fireEvent.input(screen.getByLabelText('SP Entity ID'), { target: { value: 'x' } });

    expect(change).toHaveBeenCalled();
  });

  it('copies the metadata URL and confirms through a toast', async () => {
    clip.copyToClipboard.mockImplementation(async (_text: string, ok: () => void) => ok());
    mount({ config: {} });

    await fireEvent.click(screen.getByRole('button', { name: 'Copy' }));

    await waitFor(() =>
      expect(clip.copyToClipboard).toHaveBeenCalledWith(
        `${window.location.origin}/api/auth/saml/metadata`,
        expect.any(Function),
        expect.any(Function)
      )
    );
    expect(toast.success).toHaveBeenCalledWith('Metadata URL copied to clipboard');
  });

  it('shows an error toast when the copy fails', async () => {
    clip.copyToClipboard.mockImplementation(
      async (_text: string, _ok: () => void, fail: (e: string) => void) => fail('denied')
    );
    mount({ config: {} });

    await fireEvent.click(screen.getByRole('button', { name: 'Copy' }));

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('Could not copy the metadata URL')
    );
    expect(toast.success).not.toHaveBeenCalled();
  });
});
