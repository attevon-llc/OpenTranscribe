/**
 * The page-wide shortcuts declared by `PlayerSurface` follow the single-key setting
 * (WCAG 2.1.4); the mini player's container-scoped ones do not.
 */
import { afterEach, describe, expect, it } from 'vitest';
import { render } from '@testing-library/svelte';
import { tick } from 'svelte';
import { setSingleKeyShortcuts } from '$lib/player/shortcutPrefs';
import PlayerSurface from './PlayerSurface.svelte';

afterEach(() => setSingleKeyShortcuts(true));

const keysOf = (container: HTMLElement) =>
  Array.from(container.querySelectorAll('media-hotkey')).map((el) => el.getAttribute('keys'));

describe('PlayerSurface hotkeys', () => {
  it('declares every shortcut while single-key shortcuts are on', () => {
    const { container } = render(PlayerSurface, { props: { variant: 'full' } });
    expect(keysOf(container)).toEqual(expect.arrayContaining(['Space', 'k', 'm', 'f', '0-9']));
  });

  it('drops the character keys, and only those, once the viewer turns them off', async () => {
    const { container } = render(PlayerSurface, { props: { variant: 'full' } });
    setSingleKeyShortcuts(false);
    await tick();
    expect(keysOf(container)).toEqual(['Space', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown']);
  });

  it('keeps the container-scoped mini player shortcuts when the setting is off', async () => {
    setSingleKeyShortcuts(false);
    const { container } = render(PlayerSurface, { props: { variant: 'mini' } });
    await tick();
    expect(keysOf(container)).toEqual(expect.arrayContaining(['k', 'm']));
  });
});
