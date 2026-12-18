# ui: floating panels flip and clamp

Moved intact from `CLAUDE.md` in the parent folder.

## Floating panels flip and clamp: use the `anchoredPanel` action

Every dropdown, menu, popover and suggestion list is placed by `$lib/actions/anchoredPanel`
(geometry: `$lib/actions/popoverPosition.ts`). A hand-rolled `position: absolute; top: 100%` panel opens
downward whatever the room, leaves the viewport (the owner filter in the scrolling sidebar did) and is
clipped by any `overflow: auto` ancestor.

```svelte
<button bind:this={triggerEl} on:click={toggle}>...</button>
{#if open}
  <div
    class="menu"
    bind:this={panelEl}
    use:anchoredPanel={{ anchor: triggerEl, width: 'content', edge: 'end' }}
  >
    ...
  </div>
{/if}
```

- The action **portals the panel to `<body>`** and draws it `position: fixed`. We chose the portal over
  fixed-in-place because `BaseModal`'s entrance animation and the mobile filter drawer use `transform`,
  which re-roots `position: fixed` to that ancestor; a body child has the viewport as containing block
  everywhere (`DateRangePicker` and `SegmentSpeakerDropdown` already do this). It sits at
  `--z-modal + 10`, so a panel opened inside a dialog is above it.
- Below by default; **flips above** when it does not fit below and there is more room above; sets
  `max-height` to the room on the chosen side (the panel must scroll itself: `overflow-y: auto`, or a flex
  column whose list has `min-height: 0; overflow-y: auto`); clamps horizontally; honours RTL
  (`document.documentElement.dir`). `data-side="above|below"` is exposed for styling.
- Re-places on window resize, scroll of any ancestor, and panel size changes. Do not animate `transform` on
  the panel (it is measured with `getBoundingClientRect`); fade it.
- Options: `width` (`'anchor'` default, or `'content'`), `edge` (physical `'left' | 'right'`), `minWidth`,
  `maxHeight` (a stylesheet cap the action must respect), `gap`, `margin`, `zIndex`, `portal: false`.
- **Because the panel leaves its wrapper, a click-outside check must ignore it**
  (`use:clickOutside={{ ignore: [panelEl ?? null] }}`, or `panelEl.contains(target)`), and tests find it with
  `document.querySelector`, not `container`.
- A native `<select>` is exempt (the browser flips it). The guard
  `conventions/floatingPanel.convention.test.ts` fails on a `.svelte` file that styles a
  dropdown/menu/popover/listbox/suggestion/panel `position: absolute|fixed` without the action; its
  `ALLOWED` map holds the only exceptions, each with a written reason (viewport-pinned drawers, hover-only
  tooltips, `DateRangePicker`'s own bottom-sheet placement).
