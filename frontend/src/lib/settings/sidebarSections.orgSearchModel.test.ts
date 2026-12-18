/**
 * The organization's search-model row (#978): offered only to an organization administrator on the
 * managed edition while `search.model_choice` is granted to that audience. The server refuses the
 * rest (404 with the key off, even for a superuser); the row only avoids advertising a refusal.
 */
import { describe, it, expect, vi } from 'vitest';

vi.mock('$lib/edition', () => ({ isCloudEdition: true }));

import type { CapabilitiesState } from '$stores/app/capabilities';
import { orgSearchModelOn } from './sidebarSections';

type Audience = CapabilitiesState['audience'][string];

const state = (granted: boolean, audience: Audience | undefined): CapabilitiesState => ({
  edition: 'cloud',
  loaded: true,
  capabilities: { 'search.model_choice': granted },
  audience: audience ? { 'search.model_choice': audience } : {},
  maxUploadBytes: undefined,
  apiMediatedUploadEnabled: true,
});

describe('orgSearchModelOn', () => {
  it('is on for an organization administrator with the capability aimed at that audience', () => {
    expect(orgSearchModelOn(state(true, 'org_admin'), 'org:admin')).toBe(true);
  });

  const refused: [string, CapabilitiesState, string | undefined][] = [
    ['the capability is off', state(false, 'org_admin'), 'org:admin'],
    ['it is aimed at another audience', state(true, 'user'), 'org:admin'],
    ['it names no audience', state(true, undefined), 'org:admin'],
    ['the person is an ordinary member', state(true, 'org_admin'), 'org:member'],
    ['the person has no organization role', state(true, 'org_admin'), undefined],
  ];

  it.each(refused)('is off when %s', (_why, caps, role) => {
    expect(orgSearchModelOn(caps, role)).toBe(false);
  });
});
