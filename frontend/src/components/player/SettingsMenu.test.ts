/**
 * The settings menu of the audio player is a short bar (about 74 px tall). Bounded by the
 * player, the library sized the open menu to the room left above the gear: 29 px, so Speed
 * was cut off. Video.js's own audio skins open the menu against the viewport
 * (`boundary="viewport"` on `<media-menu>`); the video player keeps the default (the video).
 */
import { describe, it, expect } from 'vitest';
import { render } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { captionSize } from '$lib/player/captionSize';
import SettingsMenu from './SettingsMenu.svelte';

describe('SettingsMenu boundary', () => {
  it('bounds the audio player menu by the viewport, not the player bar', () => {
    const { container } = render(SettingsMenu, { props: { id: 'a', audio: true } });
    expect(container.querySelector('media-menu')?.getAttribute('boundary')).toBe('viewport');
  });

  it('keeps the video player menu inside the video', () => {
    const { container } = render(SettingsMenu, { props: { id: 'v', audio: false } });
    expect(container.querySelector('media-menu')?.hasAttribute('boundary')).toBe(false);
  });
});

describe('SettingsMenu side', () => {
  it('opens the audio player menu downward so it never covers the top navigation', () => {
    const { container } = render(SettingsMenu, { props: { id: 'a', audio: true } });
    expect(container.querySelector('media-menu')?.getAttribute('side')).toBe('bottom');
  });

  it('keeps the video player menu above its controls', () => {
    const { container } = render(SettingsMenu, { props: { id: 'v', audio: false } });
    expect(container.querySelector('media-menu')?.getAttribute('side')).toBe('top');
  });
});

describe('SettingsMenu speed values in right-to-left languages', () => {
  // Arabic showed "×1" and "×0.5": a rate is a technical value, read left to right.
  it('keeps the speed hint and every rate label left to right', () => {
    const { container } = render(SettingsMenu, { props: { id: 's', audio: true } });
    const speedRow = container.querySelector('media-menu-item[commandfor="s-speed"]');
    expect(speedRow?.querySelector('[data-part="hint"]')?.getAttribute('dir')).toBe('ltr');
    const template = container.querySelector(
      'media-playback-rate-radio-group template'
    ) as HTMLTemplateElement;
    expect(template.content.querySelector('[data-part="label"]')?.getAttribute('dir')).toBe('ltr');
  });
});

describe('SettingsMenu caption size', () => {
  it('offers S, M, L and XL (100, 125, 150, 200%) in the Captions submenu, video only', () => {
    const { container } = render(SettingsMenu, { props: { id: 'c', audio: false } });
    const group = container.querySelector('#c-captions media-menu-radio-group');
    const items = Array.from(group?.querySelectorAll('media-menu-radio-item') ?? []);
    expect(items.map((item) => item.getAttribute('value'))).toEqual(['s', 'm', 'l', 'xl']);
    expect(items.map((item) => item.textContent?.trim())).toEqual(['100%', '125%', '150%', '200%']);
    expect(
      render(SettingsMenu, { props: { id: 'a', audio: true } }).container.querySelector(
        'media-menu-radio-group'
      )
    ).toBeNull();
  });

  it('remembers the chosen size', () => {
    const { container } = render(SettingsMenu, { props: { id: 'c2', audio: false } });
    const group = container.querySelector('#c2-captions media-menu-radio-group') as HTMLElement;
    group.dispatchEvent(new CustomEvent('value-change', { detail: { value: 'l' }, bubbles: true }));
    expect(get(captionSize)).toBe('l');
    group.dispatchEvent(
      new CustomEvent('value-change', { detail: { value: 'bogus' }, bubbles: true })
    );
    expect(get(captionSize)).toBe('l');
  });
});
