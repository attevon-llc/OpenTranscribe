/** `SettingsMobileNav` is the small-screen section picker: one option per row, locked rows disabled with the reason. */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';

vi.mock('$stores/locale');

import SettingsMobileNav from './SettingsMobileNav.svelte';
import type { buildSidebarSections } from '$lib/settings/sidebarSections';

const SECTIONS = [
  {
    title: 'Admin',
    items: [
      { id: 'admin-users', label: 'Users', locked: false, badge: 2 },
      { id: 'authentication', label: 'Auth', locked: true, badge: 0 },
      { id: 'audit-logs', label: 'Audit', locked: false, badge: 0 },
    ],
  },
];

function mount() {
  const onSwitch = vi.fn();
  const view = render(SettingsMobileNav, {
    props: {
      sections: SECTIONS as unknown as ReturnType<typeof buildSidebarSections>,
      activeRow: 'audit-logs',
      searchIndex: null,
      lockReason: () => 'super admin only',
      onSwitch,
      onNavigate: vi.fn(),
    },
  });
  return { ...view, onSwitch };
}

describe('SettingsMobileNav', () => {
  it('lists every row under its group and selects the open one', () => {
    const { container } = mount();
    const select = container.querySelector('select') as HTMLSelectElement;
    expect(container.querySelector('optgroup')?.getAttribute('label')).toBe('Admin');
    expect(select.value).toBe('audit-logs');
    expect(select.options).toHaveLength(3);
  });

  it('writes the badge count and the lock reason into the option text and disables a locked row', () => {
    const { container } = mount();
    const options = [...container.querySelectorAll('option')];
    expect(options.map((o) => o.textContent?.trim())).toEqual([
      'Users (2)',
      'Auth — super admin only',
      'Audit',
    ]);
    expect(options[1]?.disabled).toBe(true);
  });

  it('switches section on change', async () => {
    const { container, onSwitch } = mount();
    await fireEvent.change(container.querySelector('select') as HTMLSelectElement, {
      target: { value: 'admin-users' },
    });
    expect(onSwitch).toHaveBeenCalledWith('admin-users');
  });
});
