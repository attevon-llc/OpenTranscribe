import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());
vi.mock('$lib/api/speakerClusters', () => ({
  updateProfile: vi.fn(),
  deleteProfile: vi.fn(),
  uploadProfileAvatar: vi.fn(),
  deleteProfileAvatar: vi.fn(),
  confirmProfileGender: vi.fn(),
}));

import ProfilesSection from './ProfilesSection.svelte';
import type { SpeakerProfile } from '$lib/types/speakerCluster';

const profile = (uuid: string, voice_state?: string) =>
  ({ uuid, name: uuid, instance_count: 1, voice_state }) as unknown as SpeakerProfile;

describe('needs_sample chip', () => {
  it('shows on a profile that needs a sample, and only there', () => {
    render(ProfilesSection, {
      props: {
        profiles: [profile('a', 'needs_sample'), profile('b', 'ok'), profile('c')],
        active: true,
        reload: vi.fn(),
      },
    });
    const chips = screen.getAllByText('Add a recording to re-enable voice matching');
    expect(chips).toHaveLength(1);
    const [chip] = chips as [HTMLElement];
    expect(chip.closest('.profile-card')?.textContent).toContain('a');
  });
});
