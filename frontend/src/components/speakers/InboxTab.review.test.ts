import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());
vi.mock('$stores/app/toast', async () => (await import('$testMocks/toastMocks')).toastStoreMock());

const api = vi.hoisted(() => ({ listSpeakerReviews: vi.fn(), resolveSpeakerReview: vi.fn() }));
vi.mock('$lib/api/voiceprintUpgrade', () => api);

import InboxTab from './InboxTab.svelte';
import { toastStore } from '$stores/app/toast';

function item(uuid: string, extra: Record<string, unknown> = {}) {
  return {
    uuid,
    reason: 'rematch_disagrees',
    created_at: '2026-12-05T10:00:00Z',
    speaker_uuid: `s-${uuid}`,
    file_uuid: 'f1',
    file_title: 'Board meeting',
    speaker_label: 'SPEAKER_01',
    current_profile_uuid: 'p1',
    current_profile_name: 'Ada',
    candidate_profile_uuid: 'p2',
    candidate_profile_name: 'Grace',
    confidence: 0.81,
    confidence_display: '81%',
    actions: ['keep', 'accept', 'unlink'],
    note: null,
    preview_url: '/api/x',
    ...extra,
  };
}

const props = { loadingInbox: false, inboxItems: [], profiles: [] };

beforeEach(() => vi.clearAllMocks());

describe('Voice review section of the inbox', () => {
  it('renders nothing when there are no open reviews', async () => {
    api.listSpeakerReviews.mockResolvedValue({ items: [], next_cursor: null });
    render(InboxTab, { props });
    await waitFor(() => expect(api.listSpeakerReviews).toHaveBeenCalled());
    expect(screen.queryByTestId('voice-review')).toBeNull();
  });

  it('shows exactly the actions the API offers, with the API confidence string', async () => {
    api.listSpeakerReviews.mockResolvedValue({
      items: [
        item('r1'),
        item('r2', {
          reason: 'low_quality',
          actions: ['keep', 'unlink'],
          note: 'single_window',
          candidate_profile_name: null,
          confidence: null,
          confidence_display: null,
        }),
      ],
      next_cursor: null,
    });
    render(InboxTab, { props });
    const rows = await screen.findAllByTestId('voice-review-item');
    expect(rows).toHaveLength(2);
    const [first, second] = rows as [HTMLElement, HTMLElement];
    expect(first.textContent).toContain('81%');
    expect(first.textContent).toContain('Grace');
    expect(first.querySelector('[data-action="accept"]')).not.toBeNull();
    expect(second.querySelector('[data-action="accept"]')).toBeNull();
    expect(second.querySelector('[data-action="reembed"]')).toBeNull();
    expect(second.querySelector('[data-action="keep"]')).not.toBeNull();
    expect(second.textContent).toContain('too little clear speech');
  });

  it('answering removes the row; a 409 shows the fixed message as a toast and keeps it', async () => {
    api.listSpeakerReviews.mockResolvedValue({
      items: [item('r1'), item('r2')],
      next_cursor: null,
    });
    api.resolveSpeakerReview
      .mockResolvedValueOnce({ review_uuid: 'r1', outcome: 'resolved', resolution: 'kept' })
      .mockRejectedValueOnce({
        response: { status: 409, data: { detail: 'That profile was refused earlier.' } },
      });
    render(InboxTab, { props });
    const [row1] = (await screen.findAllByTestId('voice-review-item')) as [
      HTMLElement,
      HTMLElement,
    ];
    await fireEvent.click(row1.querySelector('[data-action="keep"]') as HTMLElement);
    await waitFor(() => expect(api.resolveSpeakerReview).toHaveBeenCalledWith('r1', 'keep'));
    await waitFor(() => expect(screen.getAllByTestId('voice-review-item')).toHaveLength(1));
    const [row2] = screen.getAllByTestId('voice-review-item') as [HTMLElement];
    await fireEvent.click(row2.querySelector('[data-action="accept"]') as HTMLElement);
    await waitFor(() =>
      expect(toastStore.error).toHaveBeenCalledWith('That profile was refused earlier.')
    );
    expect(screen.getAllByTestId('voice-review-item')).toHaveLength(1);
  });

  it('pages with the cursor', async () => {
    api.listSpeakerReviews
      .mockResolvedValueOnce({ items: [item('r1')], next_cursor: 'c1' })
      .mockResolvedValueOnce({ items: [item('r2')], next_cursor: null });
    render(InboxTab, { props });
    await screen.findAllByTestId('voice-review-item');
    await fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    await waitFor(() => expect(api.listSpeakerReviews).toHaveBeenLastCalledWith('c1'));
    await waitFor(() => expect(screen.getAllByTestId('voice-review-item')).toHaveLength(2));
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull();
  });
});
