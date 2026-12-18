/**
 * `SettingsSidebarNav` is the desktop section list: a locked row is disabled with its reason (never
 * omitted), the open row is marked, dirty rows carry the unsaved dot, and a click or a search hit
 * goes back to the modal.
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';

vi.mock('$stores/locale');
vi.mock('$lib/settings/sectionLoaders', () => ({ prefetchSectionIntent: vi.fn() }));

import SettingsSidebarNav from './SettingsSidebarNav.svelte';
import type { buildSidebarSections } from '$lib/settings/sidebarSections';
import { prefetchSectionIntent } from '$lib/settings/sectionLoaders';

const SECTIONS = [
  {
    title: 'Account',
    items: [
      { id: 'profile', label: 'Profile', locked: false, badge: 0 },
      { id: 'recording', label: 'Recording', locked: false, badge: 0 },
    ],
  },
  {
    title: 'Admin',
    items: [
      { id: 'admin-users', label: 'Users', locked: false, badge: 3 },
      { id: 'authentication', label: 'Auth', locked: true, badge: 0 },
    ],
  },
];

function mount(extra: Record<string, unknown> = {}) {
  const onSwitch = vi.fn();
  const view = render(SettingsSidebarNav, {
    props: {
      sections: SECTIONS as unknown as ReturnType<typeof buildSidebarSections>,
      activeRow: 'recording',
      dirtyState: {},
      searchIndex: null,
      prefetchRole: 'admin',
      lockReason: (id: string) => `needs ${id}`,
      onSwitch,
      onNavigate: vi.fn(),
      ...extra,
    },
  });
  return { ...view, onSwitch };
}

const item = (c: HTMLElement, id: string) =>
  c.querySelector<HTMLButtonElement>(`.nav-item[data-section="${id}"]`);

describe('SettingsSidebarNav', () => {
  it('groups rows under their headings and marks the open row', () => {
    const { container } = mount();
    expect([...container.querySelectorAll('.section-heading')].map((h) => h.textContent)).toEqual([
      'Account',
      'Admin',
    ]);
    expect(container.querySelector('.nav-item.active')?.getAttribute('data-section')).toBe(
      'recording'
    );
  });

  it('renders a locked row disabled, with its reason and a lock, not omitted', () => {
    const { container } = mount();
    const locked = item(container, 'authentication');
    expect(locked?.disabled).toBe(true);
    expect(locked?.title).toBe('needs authentication');
    expect(locked?.querySelector('.lock-indicator')).not.toBeNull();
  });

  it('shows the badge count on an open row', () => {
    const { container } = mount();
    expect(item(container, 'admin-users')?.querySelector('.nav-badge')?.textContent?.trim()).toBe(
      '3'
    );
  });

  it('marks a row with unsaved changes', () => {
    const { container } = mount({ dirtyState: { recording: true } });
    expect(item(container, 'recording')?.querySelector('.dirty-indicator')).not.toBeNull();
    expect(item(container, 'profile')?.querySelector('.dirty-indicator')).toBeNull();
  });

  it('switches on click and warms the section on hover, but not for a locked row', async () => {
    const { container, onSwitch } = mount();
    await fireEvent.click(item(container, 'profile') as HTMLElement);
    expect(onSwitch).toHaveBeenCalledWith('profile');
    await fireEvent.mouseEnter(item(container, 'profile') as HTMLElement);
    expect(prefetchSectionIntent).toHaveBeenCalledWith('profile', 'admin');
    vi.mocked(prefetchSectionIntent).mockClear();
    await fireEvent.mouseEnter(item(container, 'authentication') as HTMLElement);
    expect(prefetchSectionIntent).not.toHaveBeenCalled();
  });
});
