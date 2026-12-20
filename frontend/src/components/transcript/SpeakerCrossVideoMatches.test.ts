/**
 * The "appears in N videos" strip under a named speaker. It exists only for a speaker with a
 * real name (a placeholder such as SPEAKER_01 has no cross-video identity), counts and pluralises
 * the matches, lists the first three with their confidence and tucks the rest behind "+N more".
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: null })
);

import SpeakerCrossVideoMatches from './SpeakerCrossVideoMatches.svelte';
import type { CrossVideoMatch, SpeakerEditorEntry } from '$lib/types/speaker';

const speaker = (
  matches: CrossVideoMatch[] | undefined,
  over: Partial<SpeakerEditorEntry> = {}
): SpeakerEditorEntry => ({
  uuid: 's1',
  name: 'SPEAKER_01',
  display_name: 'Jane Doe',
  cross_video_matches: matches,
  ...over,
});

const m = (title: string, extra: Partial<CrossVideoMatch> = {}): CrossVideoMatch => ({
  title,
  confidence: 0.91,
  ...extra,
});

describe('SpeakerCrossVideoMatches', () => {
  it('renders nothing for a speaker with no matches', () => {
    const { container } = render(SpeakerCrossVideoMatches, { speaker: speaker([]) });

    expect(container.querySelector('.cross-video-compact')).toBeNull();
  });

  it.each(['SPEAKER_01', 'SPEAKER_12', ''])(
    'renders nothing for the placeholder name "%s"',
    (display_name) => {
      const { container } = render(SpeakerCrossVideoMatches, {
        speaker: speaker([m('a')], { display_name }),
      });

      expect(container.querySelector('.cross-video-compact')).toBeNull();
    }
  );

  it('still renders for a real name that merely starts with SPEAKER_', () => {
    render(SpeakerCrossVideoMatches, {
      speaker: speaker([m('a')], { display_name: 'SPEAKER_OF_THE_HOUSE' }),
    });

    expect(screen.getByText('"SPEAKER_OF_THE_HOUSE" appears in 1 video')).toBeInTheDocument();
  });

  it('says how many videos, singular and plural', () => {
    const one = render(SpeakerCrossVideoMatches, { speaker: speaker([m('a')]) });
    expect(screen.getByText('"Jane Doe" appears in 1 video')).toBeInTheDocument();
    one.unmount();

    render(SpeakerCrossVideoMatches, { speaker: speaker([m('a'), m('b')]) });
    expect(screen.getByText('"Jane Doe" appears in 2 videos')).toBeInTheDocument();
  });

  it('keeps the list closed until it is opened, and lists the matches with their confidence', async () => {
    render(SpeakerCrossVideoMatches, {
      speaker: speaker([m('Episode 1'), m('Episode 2', { confidence: 0.5 })]),
    });
    expect(screen.queryByText('Episode 1')).toBeNull();

    await fireEvent.click(screen.getByTitle('Show/hide matches'));

    expect(await screen.findByText('Episode 1')).toBeInTheDocument();
    expect(screen.getByText('91%')).toBeInTheDocument();
    expect(screen.getByText('50%')).toBeInTheDocument();
    expect(screen.getByText('Files where "Jane Doe" appears:')).toBeInTheDocument();
  });

  it('marks the current video and a match with no score', async () => {
    render(SpeakerCrossVideoMatches, {
      speaker: speaker([
        m('This one', { same_speaker: true }),
        m('Linked by profile', { confidence: undefined }),
      ]),
    });

    await fireEvent.click(screen.getByTitle('Show/hide matches'));

    expect(await screen.findByText('Current')).toBeInTheDocument();
    expect(screen.getByText('Profile Match')).toBeInTheDocument();
  });

  it('falls back to the media file title, then to an unknown-video label, and truncates long titles', async () => {
    const long = 'x'.repeat(50);
    render(SpeakerCrossVideoMatches, {
      speaker: speaker([
        { media_file_title: 'From media title', confidence: 0.8 },
        { confidence: 0.7 },
        m(long),
      ]),
    });

    await fireEvent.click(screen.getByTitle('Show/hide matches'));

    expect(await screen.findByText('From media title')).toBeInTheDocument();
    expect(screen.getByText('Unknown video')).toBeInTheDocument();
    expect(screen.getByText('x'.repeat(35) + '...')).toBeInTheDocument();
  });

  it('shows three matches inline and puts the rest behind "+N more" (at most five more listed)', async () => {
    const many = Array.from({ length: 12 }, (_, i) => m(`Video ${i + 1}`));
    render(SpeakerCrossVideoMatches, { speaker: speaker(many) });

    await fireEvent.click(screen.getByTitle('Show/hide matches'));

    expect(await screen.findByText('+9 more')).toBeInTheDocument();
    expect(document.querySelectorAll('.compact-match')).toHaveLength(3);
    expect(document.querySelectorAll('.popup-match')).toHaveLength(5);
  });

  it('a second click flips the open state back (the arrow stops pointing up)', async () => {
    render(SpeakerCrossVideoMatches, { speaker: speaker([m('Episode 1')]) });

    const toggle = screen.getByTitle('Show/hide matches');
    const arrow = () => toggle.querySelector('svg')!;
    expect(arrow()).not.toHaveClass('rotated');
    await fireEvent.click(toggle);
    await screen.findByText('Episode 1');
    expect(arrow()).toHaveClass('rotated');
    await fireEvent.click(toggle);

    expect(arrow()).not.toHaveClass('rotated');
  });
});
