/**
 * Keyboard shortcuts for both players, declared once (plan #1327 rows 30-31).
 *
 * `PLAYER_HOTKEYS` is rendered as `<media-hotkey>` declarations inside the player container:
 * https://videojs.org/docs/framework/html/guides/keyboard-shortcuts
 * https://videojs.org/docs/framework/html/reference/components/hotkey
 * The library skips unmodified shortcuts in editable fields and ignores held-key repeats of
 * toggles. It binds `j`/`l` to seek in its packaged skins; we do not (owner question Q2:
 * `L` keeps toggling loop as it did before the Video.js move, and the arrow keys already seek 10 s).
 * Video.js has no loop action, so `attachLoopHotkey` is the one shortcut we handle
 * ourselves, with the same typing safety.
 *
 * Scope: the file-detail player owns its page, so its bindings are page-wide
 * (`target="document"`); the floating mini player listens only on
 * its own container so it never fights the page underneath.
 */
import type { HotkeyProps } from '@videojs/html';

type PlayerHotkeyAction = HotkeyProps['action'];
export type PlayerHotkeyScope = NonNullable<HotkeyProps['target']>;

export interface PlayerHotkey {
  /** A `<media-hotkey keys>` pattern. */
  keys: string;
  action: PlayerHotkeyAction;
  value?: number;
}

/** Seconds the arrow keys seek. */
export const SEEK_STEP_SECONDS = 10;
/** Up/Down step volume by 0.1; the library default is 0.05. */
const VOLUME_STEP = 0.1;

/** The loop toggle: not a Video.js action, so `attachLoopHotkey` handles it. */
export const LOOP_KEY = 'l';
/** Opens the shortcuts dialog (`attachShortcutsHotkey`); `?` is Shift+/ on most layouts. */
export const SHORTCUTS_KEY = '?';

/** Key names that are not character keys: WCAG 2.1.4 covers letters, digits, punctuation, symbols. */
const NON_CHARACTER_KEYS =
  /^(Space|Arrow(Left|Right|Up|Down)|Escape|Enter|Tab|Home|End|Page(Up|Down))$/;

/** Whether a `<media-hotkey keys>` pattern is a character key shortcut (WCAG 2.1.4). */
export function isCharacterKeyPattern(keys: string): boolean {
  return !NON_CHARACTER_KEYS.test(keys);
}

export const PLAYER_HOTKEYS: readonly PlayerHotkey[] = Object.freeze([
  { keys: 'Space', action: 'togglePaused' },
  { keys: 'k', action: 'togglePaused' },
  { keys: 'ArrowLeft', action: 'seekStep', value: -SEEK_STEP_SECONDS },
  { keys: 'ArrowRight', action: 'seekStep', value: SEEK_STEP_SECONDS },
  { keys: 'ArrowUp', action: 'volumeStep', value: VOLUME_STEP },
  { keys: 'ArrowDown', action: 'volumeStep', value: -VOLUME_STEP },
  { keys: '0-9', action: 'seekToPercent' },
  { keys: 'm', action: 'toggleMuted' },
  { keys: 'f', action: 'toggleFullscreen' },
  { keys: 'c', action: 'toggleSubtitles' },
  { keys: 'i', action: 'togglePictureInPicture' },
  { keys: '>', action: 'speedUp' },
  { keys: '<', action: 'speedDown' },
] satisfies PlayerHotkey[]);

/**
 * The table with each binding's `target` set for the player that renders it. With
 * `singleKey: false` the character-key shortcuts are left out (WCAG 2.1.4; see `shortcutPrefs`).
 */
export function playerHotkeys(
  scope: PlayerHotkeyScope,
  singleKey = true
): (PlayerHotkey & { target: PlayerHotkeyScope })[] {
  return PLAYER_HOTKEYS.filter((h) => singleKey || !isCharacterKeyPattern(h.keys)).map((h) => ({
    ...h,
    target: scope,
  }));
}

/** Where a bare key is typing, not a shortcut. */
const EDITABLE = 'input, textarea, select, [contenteditable]:not([contenteditable="false"])';

/** Whether a key event aimed at *target* is someone typing (the player must ignore it). */
export function isEditableTarget(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest(EDITABLE) !== null;
}

/** A bare, unrepeated key press that is not typing: the shared guard of the handlers below. */
function isBareShortcut(event: Event, key: string, allowShift = false): event is KeyboardEvent {
  if (!(event instanceof KeyboardEvent) || event.defaultPrevented || event.repeat) return false;
  if (event.key.toLowerCase() !== key) return false;
  if (event.ctrlKey || event.metaKey || event.altKey || (!allowShift && event.shiftKey))
    return false;
  return !isEditableTarget(event.target);
}

/**
 * Toggle `media.loop` on a bare `L` keydown inside *target* (the document for the main
 * player, the container for the mini player) while *enabled()* is true. Returns the cleanup
 * function.
 */
export function attachLoopHotkey(
  target: EventTarget,
  media: HTMLMediaElement,
  enabled: () => boolean = () => true
): () => void {
  const onKeyDown = (event: Event) => {
    if (!isBareShortcut(event, LOOP_KEY) || !enabled()) return;
    event.preventDefault();
    media.loop = !media.loop;
  };
  target.addEventListener('keydown', onKeyDown);
  return () => target.removeEventListener('keydown', onKeyDown);
}

/**
 * Call *run* on a bare *key* keydown on the document while *enabled()* is true (*key* is the
 * lowercase `KeyboardEvent.key`). Returns the cleanup function.
 */
export function attachDocumentKey(
  key: string,
  run: () => void,
  enabled: () => boolean,
  allowShift = false
): () => void {
  const onKeyDown = (event: Event) => {
    if (!isBareShortcut(event, key, allowShift) || !enabled()) return;
    event.preventDefault();
    run();
  };
  document.addEventListener('keydown', onKeyDown);
  return () => document.removeEventListener('keydown', onKeyDown);
}

/** Call *open* on a bare `?` keydown on the document while *enabled()* is true. */
export function attachShortcutsHotkey(open: () => void, enabled: () => boolean): () => void {
  return attachDocumentKey(SHORTCUTS_KEY, open, enabled, true);
}
