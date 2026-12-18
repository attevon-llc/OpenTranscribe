/** The queue's dates: formatted in the interface language, never raw ISO or mid-word breaks. */
import { describe, it, expect, vi } from 'vitest';
import { render, waitFor } from '@testing-library/svelte';

vi.mock('$lib/axios', async () => (await import('$testMocks/serviceMocks')).axiosInstanceMock());
vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);
vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'de' })
);

import axiosInstance from '$lib/axios';
import QuarantinePanel from './QuarantinePanel.svelte';

const row = {
  uuid: 'f1',
  filename: 'a.wav',
  title: null,
  owner_uuid: 'o1',
  owner_display: 'owner-with-a-very-long-address@example-organisation.com',
  quarantined_at: '2026-11-03T10:00:00Z',
  legal_hold: false,
  is_quarantined: true,
  takedown_origin: 'organization',
  can_release: true,
  quarantine_reason: 'r',
  quarantined_by_display: 'Ada',
};

describe('QuarantinePanel dates', () => {
  it('formats the quarantine date in the interface language, not raw ISO', async () => {
    vi.mocked(axiosInstance.get).mockResolvedValue({
      data: { files: [row], limit: 50, next_cursor: null },
    } as never);
    const { container } = render(QuarantinePanel, { scope: 'organization' });
    await waitFor(() => expect(container.querySelector('tbody tr')).not.toBeNull());
    const text = container.querySelector('tbody')?.textContent ?? '';
    expect(text).not.toContain('2026-11-03T10:00:00Z');
    expect(text).toMatch(/3\.\s?11\.\s?2026/);
  });
});
