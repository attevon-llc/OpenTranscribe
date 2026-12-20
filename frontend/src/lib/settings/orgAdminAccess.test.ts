/**
 * The organization-admin predicate: one rule shared by the Settings sidebar and the legal-hold
 * actions, so an org-admin surface is offered only when all three conditions hold.
 */
import { describe, it, expect } from 'vitest';
import { orgAdminCapOn } from './orgAdminAccess';
import type { CapabilitiesState } from '$stores/capabilities';

const state = (over: Partial<CapabilitiesState> = {}): CapabilitiesState => ({
  edition: 'cloud',
  loaded: true,
  capabilities: { 'org.legal_hold': true },
  audience: { 'org.legal_hold': 'org_admin' },
  maxUploadBytes: undefined,
  ...over,
});

describe('orgAdminCapOn', () => {
  it('is true with the cloud edition, the capability on and the org_admin audience', () => {
    expect(orgAdminCapOn(state(), 'org.legal_hold', true)).toBe(true);
  });

  it('is false in the community edition even when the server says org_admin', () => {
    expect(orgAdminCapOn(state(), 'org.legal_hold', false)).toBe(false);
  });

  it('is false when the backend disabled the capability', () => {
    const s = state({ capabilities: { 'org.legal_hold': false } });
    expect(orgAdminCapOn(s, 'org.legal_hold', true)).toBe(false);
  });

  it.each(['user', 'team', 'platform'] as const)('is false for the %s audience', (audience) => {
    const s = state({ audience: { 'org.legal_hold': audience } });
    expect(orgAdminCapOn(s, 'org.legal_hold', true)).toBe(false);
  });

  it('is false when the key has no audience at all (an unknown key is fail-open for the capability only)', () => {
    expect(orgAdminCapOn(state({ audience: {} }), 'org.legal_hold', true)).toBe(false);
  });
});
