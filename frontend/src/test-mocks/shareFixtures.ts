/** A collection share row, shared by the sharing suites. */
import type { Share } from '$lib/types/groups';

export function makeShare(overrides: Partial<Share> = {}): Share {
  return {
    uuid: 'share-1',
    target_type: 'user',
    target_uuid: 'user-1',
    target_name: 'Alice',
    target_email: 'alice@example.com',
    member_count: null,
    permission: 'viewer',
    shared_by: { uuid: 'owner-1', full_name: 'Owner', email: 'owner@example.com' },
    created_at: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}
