/**
 * Merging speakers: nothing is sent until two or more are picked, a target is chosen and the
 * confirm button is pressed; the request names the source and the target uuid, one call per
 * source; a partial failure is reported as such and still tells the parent to refresh.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en', plurals: true })
);
vi.mock('$stores/toast');

const api = vi.hoisted(() => ({ mergeSpeakers: vi.fn() }));
vi.mock('$lib/api/speakerClusters', () => api);

import SpeakerMerge from './SpeakerMerge.svelte';
import { toastStore } from '$stores/toast';
import type { Speaker } from '$lib/types/speaker';

const toast = vi.mocked(toastStore);

const speakers: Speaker[] = [
  { uuid: 's1', name: 'SPEAKER_01', display_name: 'Alice', segment_count: 4 },
  { uuid: 's2', name: 'SPEAKER_02', display_name: 'Bob', segment_count: 1 },
  { uuid: 's3', name: 'SPEAKER_03', display_name: 'Carol', segment_count: 2 },
];

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

async function open() {
  const merged = vi.fn();
  render(SpeakerMerge, { props: { speakers }, events: { merged } } as never);
  await fireEvent.click(screen.getByRole('button', { name: /Merge Speakers/ }));
  return merged;
}

const pick = (...names: string[]) =>
  Promise.all(
    names.map((n) => fireEvent.click(screen.getByText(n).closest('label')!.querySelector('input')!))
  );

const mergeButton = () =>
  screen.getByRole('button', { name: /Merge Selected|Select at least|\(1\)/ });

describe('SpeakerMerge', () => {
  it('starts collapsed and expands on click', async () => {
    render(SpeakerMerge, { speakers });
    expect(screen.queryByText('Alice')).toBeNull();

    await fireEvent.click(screen.getByRole('button', { name: /Merge Speakers/ }));

    expect(screen.getByText('Alice')).toBeInTheDocument();
    expect(screen.getByText('Bob')).toBeInTheDocument();
  });

  it('keeps the merge button disabled until two speakers are selected', async () => {
    await open();
    expect(mergeButton()).toBeDisabled();

    await pick('Alice');
    expect(mergeButton()).toBeDisabled();

    await pick('Bob');
    expect(mergeButton()).toBeEnabled();
    expect(mergeButton()).toHaveTextContent('Merge Selected (2)');
  });

  it('sends nothing until a target is chosen, then merges each other speaker into it', async () => {
    api.mergeSpeakers.mockResolvedValue({});
    const merged = await open();
    await pick('Alice', 'Bob', 'Carol');
    await fireEvent.click(mergeButton());

    const confirm = await screen.findByRole('button', { name: 'Select Target Speaker' });
    expect(confirm).toBeDisabled();
    expect(api.mergeSpeakers).not.toHaveBeenCalled();

    const dialog = screen.getByRole('dialog');
    const bob = Array.from(dialog.querySelectorAll('label')).find(
      (l) => l.textContent?.includes('Bob')
    )!;
    await fireEvent.click(bob.querySelector('input')!);
    await fireEvent.click(screen.getByRole('button', { name: 'Confirm Merge into Bob' }));

    await waitFor(() => expect(api.mergeSpeakers).toHaveBeenCalledTimes(2));
    const pairs = api.mergeSpeakers.mock.calls
      .map(([source, target]) => `${source}>${target}`)
      .sort();
    expect(pairs).toEqual(['s1>s2', 's3>s2']);
    await waitFor(() => expect(merged).toHaveBeenCalledTimes(1));
    expect(toast.success).toHaveBeenCalledWith('Successfully merged 2 speakers into Bob');
  });

  it('reports a partial merge as a warning and still tells the parent to refresh', async () => {
    api.mergeSpeakers.mockImplementation(async (source: string) => {
      if (source === 's3') throw { response: { data: { detail: 'locked' } } };
      return {};
    });
    const merged = await open();
    await pick('Alice', 'Bob', 'Carol');
    await fireEvent.click(mergeButton());
    const dialog = await screen.findByRole('dialog');
    const bob = Array.from(dialog.querySelectorAll('label')).find(
      (l) => l.textContent?.includes('Bob')
    )!;
    await fireEvent.click(bob.querySelector('input')!);
    await fireEvent.click(screen.getByRole('button', { name: 'Confirm Merge into Bob' }));

    await waitFor(() =>
      expect(toast.warning).toHaveBeenCalledWith(
        'Partial merge: Successfully merged Alice. Failed to merge: Carol.'
      )
    );
    expect(merged).toHaveBeenCalledTimes(1);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it('reports a total failure with the server message and does not tell the parent', async () => {
    api.mergeSpeakers.mockRejectedValue({ response: { data: { detail: 'locked' } } });
    const merged = await open();
    await pick('Alice', 'Bob');
    await fireEvent.click(mergeButton());
    const dialog = await screen.findByRole('dialog');
    const bob = Array.from(dialog.querySelectorAll('label')).find(
      (l) => l.textContent?.includes('Bob')
    )!;
    await fireEvent.click(bob.querySelector('input')!);
    await fireEvent.click(screen.getByRole('button', { name: 'Confirm Merge into Bob' }));

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        'Merge failed for all speakers: Alice. Error: locked'
      )
    );
    expect(merged).not.toHaveBeenCalled();
  });

  it('cancelling the target dialog sends nothing', async () => {
    await open();
    await pick('Alice', 'Bob');
    await fireEvent.click(mergeButton());
    await fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));

    expect(api.mergeSpeakers).not.toHaveBeenCalled();
  });

  it('clear selection empties the selection', async () => {
    await open();
    await pick('Alice', 'Bob');
    await fireEvent.click(screen.getByRole('button', { name: 'Clear Selection' }));

    expect(mergeButton()).toBeDisabled();
  });
});
