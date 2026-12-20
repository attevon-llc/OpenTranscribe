/**
 * What the Settings modal itself knows about besides the open section: the counts that badge the
 * sidebar while another section is open, and whether the Legal and My takedowns rows exist.
 *
 * A per-modal factory. Every failed fetch leaves the value at zero or hidden: an endpoint that
 * 404s or 403s for this user shows no badge, not a permanent phantom count.
 */
import { writable, type Readable } from 'svelte/store';
import { TakedownNoticesApi } from '$lib/api/takedownNotices';
import { listLegalDocuments } from '$lib/api/legal';
import { countPendingApprovals, countSupportRequests } from '$lib/settings/adminLoaders';

interface ModalBadgesState {
  /** Accounts awaiting an approval decision; zero while `require_account_approval` is off. */
  pendingApprovalCount: number;
  /**
   * Support-access requests awaiting this user's decision (issue #1122), across their personal
   * workspace and, for an organization admin, their organization.
   */
  supportRequestCount: number;
  legalAvailable: boolean;
  hasTakedowns: boolean;
}

export interface ModalBadges extends Readable<ModalBadgesState> {
  setPendingApprovals(count: number): void;
  loadPendingApprovals(): Promise<void>;
  loadSupportRequests(tenancyMulti: boolean, orgTab: boolean): Promise<void>;
  /** The Legal and My takedowns rows: one read each, on mount. */
  loadRowAvailability(userUuid: string | undefined): void;
}

export function createModalBadges(): ModalBadges {
  const state = writable<ModalBadgesState>({
    pendingApprovalCount: 0,
    supportRequestCount: 0,
    legalAvailable: false,
    hasTakedowns: false,
  });
  const patch = (p: Partial<ModalBadgesState>) => state.update((s) => ({ ...s, ...p }));

  return {
    subscribe: state.subscribe,
    setPendingApprovals: (count) => patch({ pendingApprovalCount: count }),
    async loadPendingApprovals() {
      patch({ pendingApprovalCount: await countPendingApprovals() });
    },
    async loadSupportRequests(tenancyMulti, orgTab) {
      patch({ supportRequestCount: await countSupportRequests(tenancyMulti, orgTab) });
    },
    loadRowAvailability(userUuid) {
      listLegalDocuments()
        .then((list) => patch({ legalAvailable: list.length > 0 }))
        .catch(() => patch({ legalAvailable: false }));

      // A refusal (429 included) just hides the entry; nothing is logged or toasted for it.
      TakedownNoticesApi.hasAnyMine(userUuid)
        .then((any) => patch({ hasTakedowns: any }))
        .catch(() => patch({ hasTakedowns: false }));
    },
  };
}
