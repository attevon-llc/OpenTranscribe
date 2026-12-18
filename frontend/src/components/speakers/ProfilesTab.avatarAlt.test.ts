import { describe, expect, it } from 'vitest';
import { render } from '@testing-library/svelte';
import ProfilesTab from './ProfilesTab.svelte';

const profile = (name: string) => ({ uuid: 'p1', name, avatar_url: '/avatar.png' });

describe('ProfilesTab avatar text alternative', () => {
  it('uses the profile name when there is one', () => {
    const { container } = render(ProfilesTab, { props: { profiles: [profile('Ada')] } } as never);
    expect(container.querySelector('img.profile-avatar')?.getAttribute('alt')).toBe('Ada');
  });

  it('falls back to translated copy, never to hard-coded English', () => {
    const { container } = render(ProfilesTab, { props: { profiles: [profile('')] } } as never);
    expect(container.querySelector('img.profile-avatar')?.getAttribute('alt')).toBe(
      'speakers.profiles.avatarAlt'
    );
  });
});
