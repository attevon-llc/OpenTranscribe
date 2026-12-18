/** `UserTableFrame` is the shared table shell: scroll wrapper, header slot, body slot, optional class. */
import { describe, it, expect } from 'vitest';
import { render } from '@testing-library/svelte';

import UserTableFrameTestHost from './UserTableFrameTestHost.svelte';

describe('UserTableFrame', () => {
  it('puts the head slot in thead and the default slot in tbody, inside a scroll wrapper', () => {
    const { container } = render(UserTableFrameTestHost);
    expect(container.querySelector('.table-scroll-wrapper > table.users-table')).not.toBeNull();
    expect(container.querySelector('thead th')?.textContent).toBe('Head');
    expect(container.querySelector('tbody td')?.textContent).toBe('Body');
  });

  it('adds the extra class to the table and nothing else when none is given', () => {
    const plain = render(UserTableFrameTestHost);
    expect(plain.container.querySelector('table')?.getAttribute('class')).toMatch(/^users-table\b/);
    expect(plain.container.querySelector('table')?.classList.contains('extra')).toBe(false);
    plain.unmount();
    const extra = render(UserTableFrameTestHost, { props: { tableClass: 'extra' } });
    expect(extra.container.querySelector('table')?.classList.contains('extra')).toBe(true);
  });
});
