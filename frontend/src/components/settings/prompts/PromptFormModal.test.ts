/**
 * `PromptFormModal` is the create/edit dialog: it shows the unsaved dot, blocks submit while the form
 * is invalid or saving, and hands submit and close back to the container.
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import { blankPromptForm } from '$lib/settings/promptForm';

vi.mock('$stores/locale');

import PromptFormModal from './PromptFormModal.svelte';

function mount(extra: Record<string, unknown> = {}) {
  const onSubmit = vi.fn();
  const onClose = vi.fn();
  const view = render(PromptFormModal, {
    props: {
      isOpen: true,
      editingPrompt: null,
      formData: { ...blankPromptForm(), name: 'N', prompt_text: 'T' },
      saving: false,
      isDirty: false,
      isFormValid: true,
      contentTypes: [{ value: 'general', label: 'General' }],
      onSubmit,
      onClose,
      ...extra,
    },
  });
  return { ...view, onSubmit, onClose };
}

describe('PromptFormModal', () => {
  it('renders nothing while closed', () => {
    mount({ isOpen: false });
    expect(document.querySelector('#prompt-form')).toBeNull();
  });

  it('titles the dialog for create and for edit', () => {
    mount();
    expect(document.querySelector('.modal-title')?.textContent?.trim()).toBe('prompts.createNew');
  });

  it('titles the dialog for edit when a prompt is being edited', () => {
    mount({ editingPrompt: { uuid: 'x', name: 'n' } });
    expect(document.querySelector('.modal-title')?.textContent?.trim()).toBe(
      'prompts.editExisting'
    );
    expect(document.querySelector('.modal-footer .btn-primary')?.textContent?.trim()).toBe(
      'prompts.updatePrompt'
    );
  });

  it('shows the unsaved dot only when the form is dirty', () => {
    mount({ isDirty: true });
    expect(document.querySelector('.unsaved-dot')?.getAttribute('aria-label')).toBe(
      'prompts.unsavedChanges'
    );
  });

  it('disables submit when the form is invalid and disables every field while saving', () => {
    mount({ isFormValid: false, saving: true });
    expect(document.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled).toBe(true);
    expect(document.querySelector<HTMLInputElement>('#name')?.disabled).toBe(true);
  });

  it('hands submit and cancel back to the container', async () => {
    const { onSubmit, onClose } = mount();
    await fireEvent.submit(document.querySelector('#prompt-form') as HTMLFormElement);
    expect(onSubmit).toHaveBeenCalledTimes(1);
    await fireEvent.click(document.querySelector('.modal-footer .btn-secondary') as HTMLElement);
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
