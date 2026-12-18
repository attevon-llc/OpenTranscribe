/**
 * `UserInviteForm` edits the controller's invite store; the mail-readiness notice is a super_admin
 * read, and an elevated role is offered only to a viewer who may mint one.
 */
import { describe, it, expect, vi } from 'vitest';
import { get, writable } from 'svelte/store';
import { fireEvent, render } from '@testing-library/svelte';

vi.mock('$stores/locale');
vi.mock('$lib/axios');

import UserInviteForm from './UserInviteForm.svelte';

function mount(extra: Record<string, unknown> = {}) {
  const inviteForm = writable({
    email: '',
    full_name: '',
    role: 'user',
    auth_type: 'local' as const,
    expires_in_hours: 72,
  });
  const inviteSubmitting = writable(false);
  const onSend = vi.fn();
  const view = render(UserInviteForm, {
    props: { inviteForm, inviteSubmitting, onSend, authTypeLabels: {}, ...extra },
  });
  return { ...view, inviteForm, inviteSubmitting, onSend };
}

describe('UserInviteForm', () => {
  it('writes what is typed into the controller store', async () => {
    const { container, inviteForm } = mount();
    await fireEvent.input(container.querySelector('#invite-email') as HTMLInputElement, {
      target: { value: 'new@example.com' },
    });
    expect(get(inviteForm).email).toBe('new@example.com');
  });

  it('offers elevated roles only to a viewer who may mint them', () => {
    expect(mount().container.querySelectorAll('#invite-role option')).toHaveLength(1);
    const { container } = mount({ canElevate: true });
    expect(container.querySelectorAll('#invite-role option')).toHaveLength(3);
  });

  it('disables the fields and the button while an invitation is being sent', () => {
    const { container, inviteSubmitting } = mount();
    inviteSubmitting.set(true);
    return Promise.resolve().then(() => {
      expect(container.querySelector<HTMLInputElement>('#invite-email')?.disabled).toBe(true);
      expect(container.querySelector<HTMLButtonElement>('.create-button')?.disabled).toBe(true);
    });
  });

  it('sends on click', async () => {
    const { container, onSend } = mount();
    await fireEvent.click(container.querySelector('.create-button') as HTMLElement);
    expect(onSend).toHaveBeenCalledTimes(1);
  });
});
