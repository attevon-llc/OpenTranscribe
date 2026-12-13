# 08 Frontend structure and accessibility

## Goal
Components small enough to change safely, one shared design system, and an app that works by
keyboard and screen reader in every theme and in RTL.

## Evidence
- Large mixed-concern components (1,190-1,600 lines):
  - `SettingsModal.svelte`;
  - `UserManagementTable.svelte`;
  - `routes/login/+page.svelte`;
  - `transcript/SpeakerEditorPanel.svelte`;
  - `Navbar.svelte`;
  - `routes/search/+page.svelte`;
  - `settings/PromptSettings.svelte`.
- An axe-based accessibility e2e (`backend/tests/e2e/test_a11y.py`) exists, with an allowlist of known failures (`a11y-allowlist.txt`).
- Style guards exist (style literals, unused CSS, focus indicator). The design tokens may still be applied unevenly.

## Approach
1. **Combine with the owner's UX review (#125).** The review sets what the screens should be; this plan sets how the code is laid out.
2. **Split by concern.** Each large component becomes a container plus presentational parts, plus stores or services for logic.
   - Follow the Svelte 5 docs (runes, snippets, component composition).
   - Keep the `$lib`, `$components` and `$stores` aliases.
3. **Design system.** List the tokens and base components (buttons, inputs, modals, tables, pagers). Replace one-off styles, and record each base component with light, dark and RTL examples.
4. **Accessibility.**
   - Burn the axe allowlist to zero.
   - Keyboard-only walk of the main paths.
   - Screen-reader labels.
   - Focus management in modals.
   - Target: WCAG 2.2 AA.
5. **Guard:**
   - a component size and concern review rule;
   - the a11y allowlist may only shrink;
   - visual baselines per base component.

## Lanes
- FE-1: component and token inventory (read-only).
- FE-2..n: one lane per large component, after the UX decisions.
- FE-ds: design-system base components.
- FE-a11y: allowlist burn-down.

## Done when
- No component mixes unrelated concerns.
- The a11y allowlist is empty.
- Every base component has light, dark and RTL screenshots.

## Depends on
The UX review (#125). It may run beside plans 04-07: it touches only `frontend/`.
