/**
 * Focus mode (plan F-h): the file page hides the panels and comments so the player with its
 * timeline (60% of the height) and the transcript (40%) fill the viewport. One page-lifetime
 * flag; `FocusModeButton` owns the keys and the button, the page only reads it for its layout.
 */
import { writable, type Readable } from 'svelte/store';

const store = writable(false);

export const focusMode: Readable<boolean> = { subscribe: store.subscribe };

export function setFocusMode(on: boolean): void {
  store.set(on);
}
