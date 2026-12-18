import { describe, it, expect, vi } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import SpeakerEditorRow from './SpeakerEditorRow.svelte';
import type { SpeakerEditorEntry } from '$lib/types/speaker';

const speaker = (over: Partial<SpeakerEditorEntry> = {}): SpeakerEditorEntry =>
  ({
    uuid: 'sp-1',
    name: 'SPEAKER_00',
    display_name: '',
    segment_timestamps: [{ start_time: 65, uuid: 'seg-1', segment_index: 3 }],
    segment_count: 4,
    ...over,
  }) as SpeakerEditorEntry;

describe('SpeakerEditorRow', () => {
  it('tells the panel when the name is typed', async () => {
    const onChanged = vi.fn();
    const { container } = render(SpeakerEditorRow, {
      props: { speaker: speaker() },
      events: { speakerNameChanged: onChanged },
    });
    const input = container.querySelector('input[data-speaker-id="sp-1"]') as HTMLInputElement;
    await fireEvent.input(input, { target: { value: 'Ada' } });
    expect(onChanged.mock.lastCall?.[0].detail).toEqual({ speakerId: 'sp-1', newName: 'Ada' });
  });

  it('seeks the player and asks for the segment when it is not loaded yet', async () => {
    const onClick = vi.fn();
    const onLoad = vi.fn();
    const { container } = render(SpeakerEditorRow, {
      props: { speaker: speaker() },
      events: { segmentClick: onClick, loadUpTo: onLoad },
    });
    await fireEvent.click(container.querySelector('.timestamp-link') as HTMLElement);
    expect(onClick.mock.lastCall?.[0].detail).toEqual({ startTime: 65 });
    expect(onLoad.mock.lastCall?.[0].detail).toEqual({
      targetIndex: 3,
      segmentUuid: 'seg-1',
      startTime: 65,
    });
    expect(container.querySelector('.timestamp-more')).toBeTruthy();
  });
});
