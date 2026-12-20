import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import CursorPager from './CursorPager.svelte';
import { labelInNameMismatches } from '$testMocks/labelInName';

function props(overrides: Record<string, unknown> = {}) {
  return {
    page: 2,
    hasPrevious: true,
    hasNext: true,
    onprevious: vi.fn(),
    onnext: vi.fn(),
    ...overrides,
  };
}

describe('CursorPager', () => {
  it('calls back for each direction and labels the current page', async () => {
    const p = props();
    const { getByTestId, getByText } = render(CursorPager, { props: p });
    await fireEvent.click(getByTestId('cursor-pager-next'));
    await fireEvent.click(getByTestId('cursor-pager-previous'));
    expect(p.onnext).toHaveBeenCalledTimes(1);
    expect(p.onprevious).toHaveBeenCalledTimes(1);
    expect(getByText('pagination.page')).toBeTruthy();
  });

  it('disables a direction with nothing behind it and both while loading', () => {
    const first = render(CursorPager, { props: props({ page: 1, hasPrevious: false }) });
    expect((first.getByTestId('cursor-pager-previous') as HTMLButtonElement).disabled).toBe(true);
    expect((first.getByTestId('cursor-pager-next') as HTMLButtonElement).disabled).toBe(false);
    first.unmount();
    const busy = render(CursorPager, { props: props({ loading: true }) });
    expect((busy.getByTestId('cursor-pager-next') as HTMLButtonElement).disabled).toBe(true);
    expect((busy.getByTestId('cursor-pager-previous') as HTMLButtonElement).disabled).toBe(true);
  });

  it('leaves each button named by its visible text (WCAG 2.5.3)', () => {
    const { container, getByTestId } = render(CursorPager, { props: props() });
    expect(getByTestId('cursor-pager-next').hasAttribute('aria-label')).toBe(false);
    expect(getByTestId('cursor-pager-previous').hasAttribute('aria-label')).toBe(false);
    expect(labelInNameMismatches(container)).toEqual([]);
  });

  it('renders nothing for a single page', () => {
    const { queryByTestId } = render(CursorPager, {
      props: props({ page: 1, hasPrevious: false, hasNext: false }),
    });
    expect(queryByTestId('cursor-pager')).toBeNull();
  });
});
