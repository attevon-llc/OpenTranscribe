/**
 * The "Privacy & data rights" shell (issue #1132): everyone gets My data; administrators see the
 * policy tabs locked unless they are super administrators, and a locked deep link explains itself.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
vi.mock('$lib/settings/sectionLoaders', async () => {
  const Empty = (await import('$testMocks/EmptyComponent.svelte')).default;
  const load = async () => ({ default: Empty });
  return {
    sectionLoaders: {
      privacyMine: load,
      privacyPolicyTab: load,
      privacyConsentTab: load,
      privacyRetentionTab: load,
      privacyRequestsTab: load,
    },
  };
});

import PrivacyDataSection from './PrivacyDataSection.svelte';

describe('PrivacyDataSection', () => {
  it('gives a plain user only their own data, with no tab strip', async () => {
    render(PrivacyDataSection, { isAdmin: false, isSuperAdmin: false });
    expect(await screen.findByTestId('privacy-data-section')).toBeInTheDocument();
    expect(screen.queryByRole('tablist')).toBeNull();
    expect(screen.queryByText('privacyData.tabs.policy')).toBeNull();
  });

  it('shows an administrator the policy tabs disabled and a super administrator all five open', async () => {
    const admin = render(PrivacyDataSection, { isAdmin: true, isSuperAdmin: false });
    const tabs = await screen.findAllByRole('tab');
    expect(tabs).toHaveLength(5);
    expect(
      tabs.filter((t) => t.hasAttribute('disabled') || t.getAttribute('aria-disabled') === 'true')
    ).toHaveLength(4);
    admin.unmount();

    render(PrivacyDataSection, { isAdmin: true, isSuperAdmin: true });
    const open = await screen.findAllByRole('tab');
    expect(
      open.filter((t) => t.hasAttribute('disabled') || t.getAttribute('aria-disabled') === 'true')
    ).toHaveLength(0);
  });

  it('explains a locked deep link instead of rendering a blank pane', async () => {
    render(PrivacyDataSection, { isAdmin: true, isSuperAdmin: false, initialTab: 'pd-requests' });
    expect(await screen.findByText('settings.permission.superAdminTitle')).toBeInTheDocument();
  });
});
