/**
 * `UserRowActions` offers exactly the actions the row's `allowed_actions` lists; clicks go to the
 * table's handlers, the expiration editor opens for one row at a time, and a row never acts on itself.
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import { makeUser } from '$testMocks/userTableFixtures';
import type { AccountActions } from '$lib/users/accountActions';

vi.mock('$stores/locale');

import UserRowActions from './UserRowActions.svelte';

function mount(user: Record<string, unknown> = {}, extra: Record<string, unknown> = {}) {
  const accountActions = {
    lockAccount: vi.fn(),
    unlockAccount: vi.fn(),
    forceLogout: vi.fn(),
    resetUserMFA: vi.fn(),
    deleteUser: vi.fn(),
    toggleLocalFallback: vi.fn(),
  };
  const handlers = {
    onUserRecovery: vi.fn(),
    onResetPassword: vi.fn(),
    onLinkIdentity: vi.fn(),
    onOpenExpiration: vi.fn(),
    onCloseExpiration: vi.fn(),
    onSaveExpiration: vi.fn(),
  };
  const currentUser = makeUser(user);
  const view = render(UserRowActions, {
    props: {
      currentUser,
      currentUserId: 'me',
      accountActions: accountActions as unknown as AccountActions,
      ...handlers,
      ...extra,
    },
  });
  return { ...view, accountActions, handlers, currentUser };
}

describe('UserRowActions', () => {
  it('shows only unlock and recovery when the server allows nothing', () => {
    const { container } = mount({ allowed_actions: [] });
    expect(container.querySelectorAll('button')).toHaveLength(2);
    expect(container.querySelector('.unlock-button')).not.toBeNull();
    expect(container.querySelector('.recover-button')).not.toBeNull();
  });

  it('shows a label instead of actions on the viewer own row', () => {
    const { container } = mount({ uuid: 'me' });
    expect(container.querySelector('button')).toBeNull();
    expect(container.querySelector('.self-user')).not.toBeNull();
  });

  it('routes each button to its handler with the row', async () => {
    const { container, accountActions, handlers, currentUser } = mount();
    await fireEvent.click(container.querySelector('.lock-button') as HTMLElement);
    await fireEvent.click(container.querySelector('.delete-button') as HTMLElement);
    await fireEvent.click(container.querySelector('.reset-password-button') as HTMLElement);
    await fireEvent.click(container.querySelector('.link-identity-button') as HTMLElement);
    await fireEvent.click(container.querySelector('.recover-button') as HTMLElement);
    expect(accountActions.lockAccount).toHaveBeenCalledWith(currentUser);
    expect(accountActions.deleteUser).toHaveBeenCalledWith('u-1');
    expect(handlers.onResetPassword).toHaveBeenCalledWith(currentUser);
    expect(handlers.onLinkIdentity).toHaveBeenCalledWith(currentUser);
    expect(handlers.onUserRecovery).toHaveBeenCalledWith('u-1');
  });

  it('disables the expiration save and cancel while an action is in flight for the row', () => {
    const { container } = mount({}, { expirationEditUuid: 'u-1', pendingUuid: 'u-1' });
    expect(container.querySelector<HTMLInputElement>('input[type="date"]')).not.toBeNull();
    expect(container.querySelector<HTMLButtonElement>('.expiration-save-button')?.disabled).toBe(
      true
    );
    expect(container.querySelector<HTMLButtonElement>('.expiration-cancel-button')?.disabled).toBe(
      true
    );
  });

  it('opens the expiration editor from the clock button, and saves or cancels from the editor', async () => {
    const closed = mount();
    await fireEvent.click(closed.container.querySelector('.expiration-button') as HTMLElement);
    expect(closed.handlers.onOpenExpiration).toHaveBeenCalledWith(closed.currentUser);
    closed.unmount();
    const open = mount({}, { expirationEditUuid: 'u-1' });
    await fireEvent.click(open.container.querySelector('.expiration-save-button') as HTMLElement);
    await fireEvent.click(open.container.querySelector('.expiration-cancel-button') as HTMLElement);
    expect(open.handlers.onSaveExpiration).toHaveBeenCalledWith(open.currentUser);
    expect(open.handlers.onCloseExpiration).toHaveBeenCalled();
  });
});
