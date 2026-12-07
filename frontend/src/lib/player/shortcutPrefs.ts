/**
 * The "Single-key shortcuts" on/off setting (WCAG 2.1.4, Character Key Shortcuts, level A):
 * https://www.w3.org/WAI/WCAG21/Understanding/character-key-shortcuts.html
 *
 * The criterion asks for a way to turn character-key shortcuts off (or remap them, or limit them
 * to the focused control) so that speech-input and mistyped keys do not fire commands. The file
 * page binds `k m f c i < > 0-9 L t ?` page-wide, so this switch removes exactly those. Space and
 * the arrow keys are not character keys and stay. The choice is per device (`createStoredFlag`).
 */
import { createStoredFlag } from '$lib/utils/storedFlag';

export const SINGLE_KEY_SHORTCUTS_KEY = 'opentr:singleKeyShortcuts';

const flag = createStoredFlag(SINGLE_KEY_SHORTCUTS_KEY, true);

/** Whether single-key shortcuts are on. Defaults to on. */
export const singleKeyShortcuts = { subscribe: flag.subscribe };

/** Turn the shortcuts on or off and remember the choice. */
export const setSingleKeyShortcuts = flag.set;
