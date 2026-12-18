/**
 * Deleting a speaker profile (issue #1132): the server answers 202 with a purge task, not 204, so
 * the screen follows that task and shows the deletion report. 503 (an avatar object could not be
 * deleted: nothing changed) and 409 (a speaker is on a held recording) get their own sentence.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
vi.mock('$lib/api/speakerClusters', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/speakerClusters')>()),
  deleteProfile: vi.fn(),
}));
const privacy = vi.hoisted(() => ({ getPurgeStatus: vi.fn() }));
vi.mock('$lib/api/privacy', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/privacy')>()),
  PrivacyApi: privacy,
}));
vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);

import ProfilesSection from './ProfilesSection.svelte';
import type { SpeakerProfile } from '$lib/types/speakerCluster';
import { toastStore as toast } from '$stores/app/toast';
import { deleteProfile } from '$lib/api/speakerClusters';

const api = { deleteProfile: vi.mocked(deleteProfile) };

const profiles = [{ uuid: 'p1', name: 'Ada', instance_count: 1 } as SpeakerProfile];

async function deleteIt(reload = vi.fn()) {
  render(ProfilesSection, { props: { profiles, active: true, reload } });
  await fireEvent.click(screen.getByTitle('speakers.profiles.deleteBtn'));
  await fireEvent.click(await screen.findByRole('button', { name: 'modal.delete' }));
  return reload;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

describe('deleting a profile', () => {
  it('follows the purge task the 202 returned and shows what each store lost', async () => {
    api.deleteProfile.mockResolvedValue({ purge_task_id: 'task-1' });
    privacy.getPurgeStatus.mockResolvedValue({
      task_id: 'task-1',
      status: 'completed',
      counts: { postgres: { profiles_reset: 1 }, opensearch: { speaker_docs_deleted: 4 } },
      residual: { postgres: 0, opensearch: 0 },
      residual_ok: true,
      residual_unverified: [],
      audit: [],
    });
    const reload = await deleteIt();

    await waitFor(() => expect(api.deleteProfile).toHaveBeenCalledWith('p1'));
    await waitFor(() => expect(privacy.getPurgeStatus).toHaveBeenCalledWith('task-1'));
    expect(await screen.findByTestId('purge-results')).toHaveTextContent(
      'privacy.purge.storeOpensearch'
    );
    expect(await screen.findByTestId('purge-verification')).toHaveTextContent(
      'privacy.purge.residualOk'
    );
    expect(reload).toHaveBeenCalled();
  });

  it('says nothing changed and a repeat is safe on a 503', async () => {
    api.deleteProfile.mockRejectedValue({ response: { status: 503 } });
    await deleteIt();
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('speakers.error.deleteProfileRetry')
    );
    expect(privacy.getPurgeStatus).not.toHaveBeenCalled();
  });

  it('says a held recording blocks it on a 409', async () => {
    api.deleteProfile.mockRejectedValue({ response: { status: 409 } });
    await deleteIt();
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('speakers.error.deleteProfileHeld')
    );
  });

  it('opens the consent panel from a profile card, and not for a shared profile', async () => {
    const shared = { uuid: 'p2', name: 'Bo', is_shared: true } as SpeakerProfile;
    render(ProfilesSection, {
      props: { profiles: [...profiles, shared], active: true, reload: vi.fn() },
    });
    expect(screen.getAllByTestId('profile-consent-open')).toHaveLength(1);
  });
});
