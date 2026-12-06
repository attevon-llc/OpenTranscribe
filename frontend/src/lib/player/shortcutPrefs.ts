/**
 * The "Single-key shortcuts" on/off setting (WCAG 2.1.4, Character Key Shortcuts, level A):
 * https://www.w3.org/WAI/WCAG21/Understanding/character-key-shortcuts.html
 *
 * The criterion asks for a way to turn character-key shortcuts off (or remap them, or limit them
 * to the focused control) so that speech-input and mistyped keys do not fire commands. The file
 * page binds `k m f c i < > 0-9 L` page-wide, so this switch removes exactly those. Space and
 * the arrow keys are not character keys and stay.
 *
 * The choice is per device, in `localStorage`, like the other player preferences. Storage can be
 * missing or throw, so every access is guarded and the shortcuts stay on (today's behaviour).
 */
import { writable, type Readable } from 'svelte/store';

export const SINGLE_KEY_SHORTCUTS_KEY = 'opentr:singleKeyShortcuts';

function readStored(): boolean {
  try {
    return globalThis.localStorage?.getItem(SINGLE_KEY_SHORTCUTS_KEY) !== 'off';
  } catch {
    return true;
  }
}

const store = writable<boolean>(readStored());

/** Whether single-key shortcuts are on. Defaults to on. */
export const singleKeyShortcuts: Readable<boolean> = { subscribe: store.subscribe };

/** Turn the shortcuts on or off and remember the choice. */
export function setSingleKeyShortcuts(on: boolean): void {
  store.set(on);
  try {
    globalThis.localStorage?.setItem(SINGLE_KEY_SHORTCUTS_KEY, on ? 'on' : 'off');
  } catch {
    // Storage full or blocked: the choice holds for this page view only.
  }
}
