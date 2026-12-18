/** `SettingsSectionShell` renders a section's heading and description above its body. */
import { describe, it, expect } from 'vitest';
import { render } from '@testing-library/svelte';

import SettingsSectionShell from './SettingsSectionShell.svelte';
import SettingsSectionShellTestHost from './SettingsSectionShellTestHost.svelte';

describe('SettingsSectionShell', () => {
  it('renders the heading, the description and the body in that order', () => {
    const { container } = render(SettingsSectionShellTestHost, {
      props: { title: 'T', description: 'D' },
    });
    const kids = [...(container.querySelector('.content-section')?.children ?? [])].map(
      (e) => `${e.tagName}:${e.textContent}`
    );
    expect(kids).toEqual(['H3:T', 'P:D', 'SPAN:body']);
  });

  it('omits the heading and the description a panel does not give', () => {
    const { container } = render(SettingsSectionShell);
    expect(container.querySelector('.section-title')).toBeNull();
    expect(container.querySelector('.section-description')).toBeNull();
  });

  it('puts the tip beside the heading', () => {
    const { container } = render(SettingsSectionShellTestHost, {
      props: { title: 'T', tip: true },
    });
    expect(container.querySelector('.section-title-row .section-title')?.textContent).toBe('T');
    expect(container.querySelector('.section-title-row [data-testid="tip"]')).not.toBeNull();
  });
});
