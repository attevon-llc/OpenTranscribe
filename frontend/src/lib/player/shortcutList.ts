/**
 * The rows of the keyboard shortcuts dialog, generated from `PLAYER_HOTKEYS` so the dialog can
 * never list a key the player does not bind (plan F-j). Each row is one action with every key
 * that triggers it, in declaration order. `L` (loop) is not a Video.js action, so it is the one
 * extra row, from `LOOP_KEY`.
 */
import { LOOP_KEY, PLAYER_HOTKEYS, isCharacterKeyPattern } from './hotkeys';

export interface ShortcutKey {
  /** The key pattern as declared (`k`, `Space`, `ArrowLeft`, `0-9`). */
  pattern: string;
  /** Whether this key stops working when single-key shortcuts are turned off. */
  singleKey: boolean;
}

export interface ShortcutRow {
  /** i18n key (under `fileDetail.shortcuts.action`) naming what the row does. */
  labelKey: string;
  keys: ShortcutKey[];
}

const LABEL_KEY: Record<string, string> = {
  togglePaused: 'playPause',
  seekStep: 'seek',
  volumeStep: 'volume',
  seekToPercent: 'seekToPercent',
  toggleMuted: 'mute',
  toggleFullscreen: 'fullscreen',
  toggleSubtitles: 'captions',
  togglePictureInPicture: 'pictureInPicture',
  speedUp: 'speedUp',
  speedDown: 'speedDown',
};

/** The row an action and its sign belong to: seek and volume have a row per direction. */
function rowId(action: string, value: number | undefined): string {
  if (action === 'seekStep') return (value ?? 0) < 0 ? 'seekBack' : 'seekForward';
  if (action === 'volumeStep') return (value ?? 0) < 0 ? 'volumeDown' : 'volumeUp';
  return LABEL_KEY[action] ?? action;
}

export function shortcutRows(): ShortcutRow[] {
  const rows = new Map<string, ShortcutRow>();
  for (const { keys, action, value } of PLAYER_HOTKEYS) {
    const id = rowId(action, value);
    const row = rows.get(id) ?? { labelKey: `fileDetail.shortcuts.action.${id}`, keys: [] };
    row.keys.push({ pattern: keys, singleKey: isCharacterKeyPattern(keys) });
    rows.set(id, row);
  }
  rows.set('loop', {
    labelKey: 'fileDetail.shortcuts.action.loop',
    keys: [{ pattern: LOOP_KEY, singleKey: true }],
  });
  return [...rows.values()];
}
