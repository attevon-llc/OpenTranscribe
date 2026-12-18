import { beforeEach, describe, expect, it, vi } from 'vitest';
import { get } from 'svelte/store';

const listEngines = vi.fn();
vi.mock('$lib/api/live', () => ({
  LiveApi: { listEngines: (...a: unknown[]) => listEngines(...a) },
}));

import { liveAvailable, loadLiveAvailability } from '$stores/live/liveAvailability';

const engine = (over: Record<string, unknown>) => ({
  engine: 'parakeet',
  installed: true,
  licence_accepted: true,
  languages: ['en'],
  latency_class: 'medium',
  capacity_free: 1,
  ...over,
});

beforeEach(() => {
  listEngines.mockReset();
  liveAvailable.set(false);
});

describe('loadLiveAvailability', () => {
  it('is available when an installed engine has its licence accepted', async () => {
    listEngines.mockResolvedValue([engine({ installed: false }), engine({ engine: 'whisper' })]);
    await loadLiveAvailability();
    expect(get(liveAvailable)).toBe(true);
  });

  it('is unavailable when no engine is usable', async () => {
    listEngines.mockResolvedValue([
      engine({ licence_accepted: false }),
      engine({ installed: false }),
    ]);
    await loadLiveAvailability();
    expect(get(liveAvailable)).toBe(false);
  });

  it('is unavailable when the read fails', async () => {
    liveAvailable.set(true);
    listEngines.mockRejectedValue(new Error('403'));
    await loadLiveAvailability();
    expect(get(liveAvailable)).toBe(false);
  });
});
