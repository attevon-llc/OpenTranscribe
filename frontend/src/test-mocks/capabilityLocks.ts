/**
 * Sets the loaded capabilities of a community deployment for a suite that tests a
 * deployment-owned (locked) control. Kept apart from the `vi.mock` factory modules because it
 * imports the real `$stores/capabilities`. Pair with `afterEach(() => resetCapabilities())`.
 */
import { capabilities } from '$stores/capabilities';

export const lockCapabilities = (caps: Record<string, boolean>) => {
  capabilities.set({
    edition: 'community',
    loaded: true,
    capabilities: caps,
    audience: {},
    maxUploadBytes: undefined,
    apiMediatedUploadEnabled: true,
  });
};
