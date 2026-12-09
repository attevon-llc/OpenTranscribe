import { describe, it, expect } from 'vitest';
import { privacyDataTabs, resolvePrivacyDataTab } from './privacyDataTabs';

describe('privacyDataTabs', () => {
  it('gives a plain user only their own data', () => {
    expect(privacyDataTabs({ isAdmin: false, isSuperAdmin: false })).toEqual([
      { id: 'pd-mine', locked: false },
    ]);
  });

  it('shows an administrator the four policy tabs locked, not omitted', () => {
    const tabs = privacyDataTabs({ isAdmin: true, isSuperAdmin: false });
    expect(tabs.map((t) => t.id)).toEqual([
      'pd-mine',
      'pd-policy',
      'pd-consent',
      'pd-retention',
      'pd-requests',
    ]);
    expect(tabs.filter((t) => t.locked).map((t) => t.id)).toEqual([
      'pd-policy',
      'pd-consent',
      'pd-retention',
      'pd-requests',
    ]);
  });

  it('opens every tab for a super administrator', () => {
    const tabs = privacyDataTabs({ isAdmin: true, isSuperAdmin: true });
    expect(tabs.every((t) => !t.locked)).toBe(true);
    expect(tabs).toHaveLength(5);
  });
});

describe('resolvePrivacyDataTab', () => {
  it('keeps an openable request', () => {
    const tabs = privacyDataTabs({ isAdmin: true, isSuperAdmin: true });
    expect(resolvePrivacyDataTab('pd-requests', tabs)).toBe('pd-requests');
  });

  it('falls back to My data for a locked or missing tab', () => {
    const locked = privacyDataTabs({ isAdmin: true, isSuperAdmin: false });
    expect(resolvePrivacyDataTab('pd-policy', locked)).toBe('pd-mine');
    const none = privacyDataTabs({ isAdmin: false, isSuperAdmin: false });
    expect(resolvePrivacyDataTab('pd-consent', none)).toBe('pd-mine');
  });
});
