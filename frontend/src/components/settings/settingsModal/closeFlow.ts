/**
 * Closing the Settings modal: straight away when nothing is unsaved, else behind a confirmation.
 * Escape closes it too, except while a nested dialog owns that key.
 */
import { get, writable, type Writable } from 'svelte/store';
import { page } from '$app/state';
import { afterNavigate } from '$app/navigation';
import { reopenSettingsAfterBack } from '$lib/settings/returnToSettings';
import { settingsModalStore } from '$stores/settingsModalStore';
import type { RecordingForm } from '$lib/settings/recordingForm';

export interface CloseFlow {
  /** Bind to the unsaved-changes `ConfirmationModal`'s `isOpen`. */
  confirming: Writable<boolean>;
  attempt(): void;
  /** Closes now and drops every unsaved edit. */
  close(): void;
  onKeyDown(event: KeyboardEvent): void;
  /** Call once while the component initializes. */
  closeOnNavigate(isOpen: () => boolean): void;
}

export function createCloseFlow(recordingForm: RecordingForm): CloseFlow {
  const confirming = writable(false);

  function close() {
    settingsModalStore.close();
    confirming.set(false);
    // Profile & password fields live in UserProfileSettings, which unmounts when the modal
    // closes and re-initializes from authStore on its next mount.
    void recordingForm.load();
    settingsModalStore.clearAllDirty();
  }

  function attempt() {
    if (settingsModalStore.hasAnyDirty(get(settingsModalStore))) confirming.set(true);
    else close();
  }

  function onKeyDown(event: KeyboardEvent) {
    if (event.key !== 'Escape' || !get(settingsModalStore).isOpen) return;
    // A nested BaseModal (support-access request, break-glass, approve, access log...) owns
    // this Escape: its own handler closes it. Closing the whole settings dialog as well threw
    // away an in-progress break-glass confirmation along with it.
    if (document.querySelector('.modal-backdrop')) return;
    attempt();
  }

  // The modal closes itself on every route change, then a browser Back onto a page it was open
  // over reopens it on the section it was left on. Driven by afterNavigate, not a `$:` over
  // `page.url`: an imported `page` is not a tracked dependency of a legacy reactive statement,
  // so that form never re-ran on navigation and "Open full screen" left Settings floating over
  // the new page. Closing comes first so a popstate that reopens the modal is not immediately
  // closed by its own path change.
  function closeOnNavigate(isOpen: () => boolean) {
    let previousPath = page.url.pathname;
    afterNavigate(({ type, to }) => {
      const newPath = to?.url.pathname ?? page.url.pathname;
      if (isOpen() && newPath !== previousPath) close();
      previousPath = newPath;
      if (type === 'popstate') reopenSettingsAfterBack();
    });
  }

  return { confirming, attempt, close, onKeyDown, closeOnNavigate };
}
