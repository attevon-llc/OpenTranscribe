/**
 * Per-role engine health on the Recovery tab (admin). The server reads the engine and counts the
 * waiting tasks; the card renders the roles in the interface language and says when it cannot read.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLookupLocale()
);

const api = vi.hoisted(() => ({ fetchEngineRoles: vi.fn() }));
vi.mock('$lib/api/engineRoles', () => api);

import EngineRoleHealthCard from './EngineRoleHealthCard.svelte';

const embed = {
  role: 'text.embed',
  label: 'search embeddings',
  ready: false,
  state: 'degraded',
  state_display: 'Degraded',
  detail: 'embed-minilm-l6: out_of_memory',
  waiting: 3,
};
const pii = {
  role: 'text.pii',
  label: 'PII detection',
  ready: true,
  state: 'ready',
  state_display: 'Ready',
  detail: null,
  waiting: 0,
};

beforeEach(() => {
  vi.clearAllMocks();
});

describe('EngineRoleHealthCard', () => {
  it('lists each role with its state, the engine reason and the waiting count', async () => {
    api.fetchEngineRoles.mockResolvedValue([embed, pii]);
    render(EngineRoleHealthCard);

    const row = (await screen.findByText('search embeddings')).closest('tr');
    expect(row?.textContent).toContain('Degraded');
    expect(row?.textContent).toContain('embed-minilm-l6: out_of_memory');
    expect(row?.textContent).toContain('3');
    expect(screen.getByText('PII detection').closest('tr')?.textContent).toContain('Ready');
  });

  it("keeps the server's words for a state this build has no key for", async () => {
    api.fetchEngineRoles.mockResolvedValue([
      { ...embed, state: 'rebalancing', state_display: 'Rebalancing' },
    ]);
    render(EngineRoleHealthCard);

    const row = (await screen.findByText('search embeddings')).closest('tr');
    expect(row?.textContent).toContain('Rebalancing');
  });

  it('says it could not read the roles instead of showing an empty table', async () => {
    api.fetchEngineRoles.mockRejectedValue(new Error('503'));
    render(EngineRoleHealthCard);

    expect(await screen.findByText("Could not read the engine's role health.")).toBeTruthy();
    expect(screen.queryByRole('table')).toBeNull();
  });
});
