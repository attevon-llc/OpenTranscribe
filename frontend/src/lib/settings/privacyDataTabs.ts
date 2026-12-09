/**
 * Which tabs the "Privacy & data rights" settings section offers.
 *
 * `pd-mine` is for everyone: a person's own consent, exports and requests. The four policy tabs
 * are administrator tabs; the routes behind them are super_admin only (an organization
 * administrator uses the same panels in the organization's privacy section, scoped by the server).
 * A tab a user's tier cannot open is returned `locked` rather than dropped, the Settings
 * convention for a privilege the user merely lacks. The server is the authority; this only
 * decides what is worth rendering.
 */

export type PrivacyDataTabId =
  | 'pd-mine'
  | 'pd-policy'
  | 'pd-consent'
  | 'pd-retention'
  | 'pd-requests';

export interface PrivacyDataTab {
  id: PrivacyDataTabId;
  locked: boolean;
}

export interface PrivacyDataAccess {
  isAdmin: boolean;
  isSuperAdmin: boolean;
}

const ADMIN_TABS: PrivacyDataTabId[] = ['pd-policy', 'pd-consent', 'pd-retention', 'pd-requests'];

export function privacyDataTabs(access: PrivacyDataAccess): PrivacyDataTab[] {
  const tabs: PrivacyDataTab[] = [{ id: 'pd-mine', locked: false }];
  if (access.isAdmin) {
    for (const id of ADMIN_TABS) tabs.push({ id, locked: !access.isSuperAdmin });
  }
  return tabs;
}

/**
 * The tab to show for a requested one: the request when it is openable, otherwise the first
 * openable tab (always `pd-mine`), so a demoted administrator never lands on a locked pane.
 */
export function resolvePrivacyDataTab(
  requested: PrivacyDataTabId,
  tabs: PrivacyDataTab[]
): PrivacyDataTabId {
  const wanted = tabs.find((tab) => tab.id === requested && !tab.locked);
  return wanted?.id ?? 'pd-mine';
}
