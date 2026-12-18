import { describe, it, expect, vi } from 'vitest';
import { render } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
vi.mock('$lib/i18n', () => ({
  translateSpeakerLabel: (name: string) => name.replace(/^SPEAKER_(\d+)$/, 'Speaker $1'),
}));

import SpeakerStats from './SpeakerStats.svelte';

/** The server's shape: every key present, talk time ranked with each share. */
function analytics() {
  return {
    word_count: 10,
    duration_seconds: 120,
    talk_time: {
      by_speaker: [
        { speaker: 'SPEAKER_00', seconds: 60, percent: 60 },
        { speaker: 'SPEAKER_01', seconds: 40, percent: 40 },
      ],
      total: 100,
    },
    interruptions: { by_speaker: {}, total: 0 },
    turn_taking: { by_speaker: {}, total_turns: 0 },
    questions: { by_speaker: {}, total: 0 },
  };
}

describe('SpeakerStats talk-time cards', () => {
  it('translates unnamed speakers and keeps assigned names', () => {
    const { container } = render(SpeakerStats, {
      props: {
        analytics: analytics(),
        speakerList: [
          { name: 'SPEAKER_00', display_name: '' },
          { name: 'SPEAKER_01', display_name: 'Alice' },
        ],
      },
    });
    const text = container.textContent ?? '';
    expect(text).toContain('Speaker 00');
    expect(text).toContain('Alice');
    expect(text).not.toContain('SPEAKER_00');
  });

  it('renders the speakers in the order and with the shares the server sends', () => {
    const data = analytics();
    data.talk_time.by_speaker = [
      { speaker: 'SPEAKER_01', seconds: 40, percent: 40 },
      { speaker: 'SPEAKER_00', seconds: 60, percent: 60 },
    ];
    const { container } = render(SpeakerStats, {
      props: { analytics: data, speakerList: [] },
    });
    const names = [...container.querySelectorAll('.speaker-name-chip')].map((n) => n.textContent);
    expect(names).toEqual(['Speaker 01', 'Speaker 00']);
    expect(container.textContent).toContain('40.0%');
  });
});
