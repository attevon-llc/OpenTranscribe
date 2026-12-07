/**
 * The shortcuts dialog's rows come from `PLAYER_HOTKEYS`: every bound key appears exactly once,
 * and a key's single-key flag matches what turning the setting off removes.
 */
import { describe, expect, it } from 'vitest';
import { LOOP_KEY, PLAYER_HOTKEYS, playerHotkeys } from './hotkeys';
import { shortcutRows } from './shortcutList';

const listed = () => shortcutRows().flatMap((r) => r.keys);

describe('shortcutRows', () => {
  it('lists every key the player binds, once, plus the loop key', () => {
    const patterns = listed().map((k) => k.pattern);
    expect(patterns.toSorted()).toEqual(
      [...PLAYER_HOTKEYS.map((h) => h.keys), LOOP_KEY].toSorted()
    );
  });

  it('groups play and pause under one row with both Space and K', () => {
    const row = shortcutRows().find((r) => r.labelKey.endsWith('.playPause'));
    expect(row?.keys.map((k) => k.pattern)).toEqual(['Space', 'k']);
  });

  it('gives seek and volume a row per direction', () => {
    const labels = shortcutRows().map((r) => r.labelKey.split('.').pop());
    expect(labels).toEqual(
      expect.arrayContaining(['seekBack', 'seekForward', 'volumeUp', 'volumeDown'])
    );
  });

  it('flags exactly the keys that the single-key setting removes', () => {
    const flagged = listed()
      .filter((k) => k.singleKey)
      .map((k) => k.pattern)
      .toSorted();
    const removed = PLAYER_HOTKEYS.map((h) => h.keys)
      .filter((k) => !playerHotkeys('document', false).some((h) => h.keys === k))
      .concat(LOOP_KEY)
      .toSorted();
    expect(flagged).toEqual(removed);
    expect(flagged).not.toContain('Space');
    expect(flagged).not.toContain('ArrowLeft');
  });
});
