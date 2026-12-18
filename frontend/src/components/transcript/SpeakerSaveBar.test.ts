import { describe, it, expect, vi } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';
import { tick } from 'svelte';

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import SpeakerSaveBar from './SpeakerSaveBar.svelte';

describe('SpeakerSaveBar', () => {
  it('disables Save until a name changed and announces the save when clicked', async () => {
    const onSave = vi.fn();
    const { getByRole, rerender } = render(SpeakerSaveBar, {
      props: { speakerNamesChanged: false },
      events: { saveSpeakerNames: onSave },
    });
    const button = getByRole('button') as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    await rerender({ speakerNamesChanged: true });
    await fireEvent.click(button);
    expect(onSave).toHaveBeenCalled();
  });

  it('shows rename propagation after a save finishes and clears it on the completion event', async () => {
    const { queryByTestId, rerender } = render(SpeakerSaveBar, {
      speakerNamesChanged: true,
      savingSpeakers: true,
    });
    expect(queryByTestId('rename-propagation-pending')).toBeNull();
    await rerender({ savingSpeakers: false });
    await tick();
    expect(queryByTestId('rename-propagation-pending')).toBeTruthy();
    window.dispatchEvent(new CustomEvent('speaker-rename-propagation'));
    await tick();
    expect(queryByTestId('rename-propagation-pending')).toBeNull();
  });
});
