/**
 * The password-change card is offered only to `local` accounts: a directory (`ldap`) account has
 * no local password, and the API refuses to set one (400), so the form must not be rendered.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/svelte';
import { tick } from 'svelte';

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());
vi.mock('$lib/axios', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
  isRequestCancelled: () => false,
}));
vi.mock('$lib/passwordPolicy', async (importOriginal) => {
  const actual = await importOriginal<typeof import('$lib/passwordPolicy')>();
  return { ...actual, loadPasswordPolicy: () => Promise.resolve(actual.FALLBACK_PASSWORD_POLICY) };
});

// The child panels fetch their own data; this suite scopes to the card the auth type gates.
function noopComponent() {
  return () => {};
}
vi.mock('$components/settings/LanguageSettings.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/settings/SecuritySettings.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/settings/ActiveSessionsPanel.svelte', () => ({ default: noopComponent() }));
vi.mock('$components/settings/AccountErasureCard.svelte', () => ({ default: noopComponent() }));

import UserProfileSettings from './UserProfileSettings.svelte';
import { authStore } from '$stores/auth';

type AuthUser = NonNullable<Parameters<typeof authStore.setUser>[0]>;

const CHANGE_PASSWORD_TITLE = 'settings.profile.changePassword';

function signIn(authType: string) {
  authStore.setUser({
    uuid: '0b7c3d4e-1f2a-4b5c-8d9e-0f1a2b3c4d5e',
    email: 'jane@example.com',
    full_name: 'Jane',
    role: 'user',
    auth_type: authType,
  } as AuthUser);
}

beforeEach(() => {
  authStore.setUser(null);
});

describe('UserProfileSettings password card by auth type', () => {
  it('shows the password-change form for a local account', async () => {
    signIn('local');
    render(UserProfileSettings);
    await tick();
    expect(screen.getByText(CHANGE_PASSWORD_TITLE).tagName).toBe('H4');
    expect(document.getElementById('currentPassword')?.getAttribute('type')).toBe('password');
  });

  it('hides the password-change form for an ldap account', async () => {
    signIn('ldap');
    render(UserProfileSettings);
    await tick();
    expect(screen.queryByText(CHANGE_PASSWORD_TITLE)).toBeNull();
    expect(document.getElementById('currentPassword')).toBeNull();
  });
});
