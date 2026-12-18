/**
 * An imported transcript has no audio: the speaker panel says no voiceprints are made, and does
 * not offer the voiceprint consent control or the privacy policy lookup.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/svelte';

const api = vi.hoisted(() => ({ getEffective: vi.fn() }));
vi.mock('$lib/api/privacy', () => ({ PrivacyApi: api }));
vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import SpeakerEditorPanel from './SpeakerEditorPanel.svelte';

const speaker = {
  uuid: 's1',
  name: 'Alice',
  display_name: '',
  segment_timestamps: [],
  segment_count: 0,
};

describe('SpeakerEditorPanel for an imported transcript', () => {
  it('explains that no voiceprints are made', () => {
    render(SpeakerEditorPanel, {
      props: { file: { uuid: 'f1', source_kind: 'import' }, speakerList: [speaker] },
    });
    expect(screen.getByTestId('imported-no-voiceprint-notice').textContent).toContain(
      'no voiceprint'
    );
    expect(api.getEffective).not.toHaveBeenCalled();
  });

  it('shows no such text for a recording', () => {
    api.getEffective.mockResolvedValue({
      organization_uuid: null,
      voiceprint_matching: { enabled: true, locked_by: null },
      gender_inference: { enabled: true, locked_by: null },
    });
    render(SpeakerEditorPanel, { props: { file: { uuid: 'f2' }, speakerList: [speaker] } });
    expect(screen.queryByTestId('imported-no-voiceprint-notice')).toBeNull();
  });
});
