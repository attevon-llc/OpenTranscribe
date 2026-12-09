# Settings type and density (the settings standard)

Every settings panel uses ONE size per role, from the `--settings-*` tokens in `theme.css` (built
on the `--font-size-*` / `--space-*` scales; no literals). Basis: Material 3 type scale (body medium
14px for text and controls, title small/medium for headings) and its desktop density guidance, Apple
HIG settings layouts, WCAG 2.2 SC 1.4.12 (text spacing: no fixed heights on text) and SC 2.5.8
(targets at least 24x24 px).

| Role                                                                        | Token                                            | Size / weight                              |
| --------------------------------------------------------------------------- | ------------------------------------------------ | ------------------------------------------ |
| Section title (the modal's `h3.section-title`)                              | `--settings-section-title-size`                  | 20px / 600, tight                          |
| Section and tab description (`.section-description`, `.settings-tab-intro`) | `--settings-help-size`                           | 13px / 400, secondary                      |
| Tab label                                                                   | `ui/Tabs`                                        | 14px / 500                                 |
| Card title (`SettingsCard`, `h4.settings-card-title`)                       | `--settings-card-title-size`                     | 15px / 600                                 |
| Item title (a row or provider name inside a card)                           | `--settings-item-title-size`                     | 14px / 500-600                             |
| Field label                                                                 | `--settings-label-size`                          | 14px / 500                                 |
| Body and control text (the `.settings-content` default)                     | `--settings-text-size`                           | 14px / 400, snug                           |
| Help, hint, meta                                                            | `--settings-help-size`                           | 13px / 400, secondary                      |
| Badge, pill, chip                                                           | `--settings-badge-size`                          | 12px / 500                                 |
| Control height                                                              | fields (`form-elements.css`) and `.btn`          | 38px; compact rows `.field-sm` / `.btn-sm` |
| Card                                                                        | `--settings-card-padding`, `--settings-card-gap` | 16px padding, 16px between cards           |
| Inside a card                                                               | `--settings-stack-gap`                           | 12px between groups                        |
| Dense list row (model library, provider lists)                              | `--settings-row-padding-block` / `-inline`       | 8px x 12px                                 |
| Click/touch target                                                          | `--target-min`                                   | 24px minimum                               |

- `.settings-content` sets 14px / snug, so text that names no size never renders at the 16px page default.
- A card is `transcription/SettingsCard` (self-styled; no `.tx-form` ancestor needed). Do not hand-roll a
  bordered `.settings-section` with an `h3.section-title`: the `h3` belongs to the modal heading.
- Selection controls: a radio group or segmented control for 2 to 4 exclusive options with a hint each;
  a `<select>` for one-of-many past about 5 (NN/g, "Dropdowns: design guidelines"); a switch (`ui/Toggle`)
  for an on/off that applies at once; checkboxes for independent multi-select. Row actions beyond the one
  primary action go in an overflow menu (`ui/CardMenu`).
