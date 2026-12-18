/** `RecordingSettingsPanel` is the Recording form; it edits the modal's form store and calls its actions. */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import { writable } from 'svelte/store';
import type { RecordingForm, RecordingFormState } from '$lib/settings/recordingForm';

vi.mock('$stores/locale');

import RecordingSettingsPanel from './RecordingSettingsPanel.svelte';

function mount(partial: Partial<RecordingFormState> = {}) {
  const state = writable<RecordingFormState>({
    maxDuration: 120,
    quality: 'high',
    autoStop: true,
    changed: false,
    loading: false,
    ...partial,
  });
  const form = {
    ...state,
    load: vi.fn(),
    save: vi.fn(),
    reset: vi.fn(),
    markChanged: vi.fn(),
  } as unknown as RecordingForm;
  return { ...render(RecordingSettingsPanel, { props: { form } }), form, state };
}

describe('RecordingSettingsPanel', () => {
  it('shows the stored values', () => {
    const { container } = mount({ maxDuration: 90, quality: 'standard', autoStop: false });
    expect(container.querySelector<HTMLInputElement>('#maxRecordingDuration')?.value).toBe('90');
    expect(container.querySelector<HTMLSelectElement>('#recordingQuality')?.value).toBe('standard');
    expect(container.querySelector<HTMLInputElement>('input[type="checkbox"]')?.checked).toBe(
      false
    );
  });

  it('marks the form changed when a field is edited', async () => {
    const { container, form } = mount();
    await fireEvent.input(container.querySelector('#maxRecordingDuration') as HTMLInputElement, {
      target: { value: '60' },
    });
    await fireEvent.change(container.querySelector('#recordingQuality') as HTMLSelectElement, {
      target: { value: 'maximum' },
    });
    expect(form.markChanged).toHaveBeenCalledTimes(2);
  });

  it('keeps Save disabled until something changed, and disables both buttons while loading', () => {
    const idle = mount();
    expect(idle.container.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled).toBe(
      true
    );
    idle.unmount();
    const busy = mount({ changed: true, loading: true });
    expect(busy.container.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled).toBe(
      true
    );
    expect(busy.container.querySelector<HTMLButtonElement>('button[type="button"]')?.disabled).toBe(
      true
    );
  });

  it('saves on submit and resets on the reset button', async () => {
    const { container, form } = mount({ changed: true });
    await fireEvent.submit(container.querySelector('form') as HTMLFormElement);
    await fireEvent.click(container.querySelector('button[type="button"]') as HTMLElement);
    expect(form.save).toHaveBeenCalledTimes(1);
    expect(form.reset).toHaveBeenCalledTimes(1);
  });
});
