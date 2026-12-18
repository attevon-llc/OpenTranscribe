/**
 * `UserCreateForm` owns the add-user fields. A password field exists only for a local account; the
 * entered values go back to the table, which validates, confirms an elevated role and calls the API.
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';

vi.mock('$stores/locale');

import UserCreateForm from './UserCreateForm.svelte';

const LABELS = { local: 'Local', ldap: 'LDAP' };

function mount(extra: Record<string, unknown> = {}) {
  const onCreate = vi.fn();
  const view = render(UserCreateForm, {
    props: { onCreate, authTypeLabels: LABELS, passwordMinLength: 14, ...extra },
  });
  return { ...view, onCreate };
}

describe('UserCreateForm', () => {
  it('asks for a password of the server minimum length for a local account', () => {
    const { container } = mount();
    const password = container.querySelector<HTMLInputElement>('#password');
    expect(password?.minLength).toBe(14);
    expect(container.querySelector('.external-note')).toBeNull();
  });

  it('hides the password and explains why for an external account', async () => {
    const { container } = mount();
    await fireEvent.change(container.querySelector('#auth-type') as HTMLSelectElement, {
      target: { value: 'ldap' },
    });
    expect(container.querySelector('#password')).toBeNull();
    expect(container.querySelector('.external-note')).not.toBeNull();
  });

  it('offers elevated roles, with a warning for super_admin, only to a viewer who may mint them', async () => {
    const plain = mount();
    expect(
      [...plain.container.querySelectorAll('#role option')].map((o) => o.getAttribute('value'))
    ).toEqual(['user']);
    plain.unmount();
    const elevated = mount({ canElevate: true });
    expect(elevated.container.querySelectorAll('#role option')).toHaveLength(3);
    expect(elevated.container.querySelector('.role-warning')).toBeNull();
    await fireEvent.change(elevated.container.querySelector('#role') as HTMLSelectElement, {
      target: { value: 'super_admin' },
    });
    expect(elevated.container.querySelector('.role-warning')).not.toBeNull();
  });

  it('hands the entered values to the table on submit', async () => {
    const { container, onCreate } = mount();
    await fireEvent.input(container.querySelector('#username') as HTMLInputElement, {
      target: { value: 'Ada' },
    });
    await fireEvent.input(container.querySelector('#email') as HTMLInputElement, {
      target: { value: 'ada@example.com' },
    });
    await fireEvent.input(container.querySelector('#password') as HTMLInputElement, {
      target: { value: 'a-long-password' },
    });
    await fireEvent.click(container.querySelector('.create-button') as HTMLElement);
    expect(onCreate).toHaveBeenCalledWith({
      username: 'Ada',
      email: 'ada@example.com',
      password: 'a-long-password',
      role: 'user',
      authType: 'local',
      needsPassword: true,
    });
  });
});
