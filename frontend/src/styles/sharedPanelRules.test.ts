/**
 * One home for a settings-panel rule (duplicate-code ratchet). `settings-*-panels.css` holds the
 * rules a family of panels shares, each rooted at the family class; a panel keeps only the
 * declarations that differ. These scans fail when a panel restates a declaration its family sheet
 * already makes for the same selector, or when a component rebuilds a shared utility class.
 */
import { describe, it, expect } from 'vitest';
import fs from 'fs';
import path from 'path';
import { SRC, atEveryWidth, cssRules, rel, styleOf, walkSource } from './sourceTree';

const FAMILIES = [
  { root: 'ops-panel', sheet: 'styles/settings-ops-panels.css' },
  { root: 'auth-panel', sheet: 'styles/settings-auth-panels.css' },
  { root: 'form-panel', sheet: 'styles/settings-form-panels.css' },
  { root: 'provider-panel', sheet: 'styles/settings-provider-panels.css' },
];

const read = (file: string) => fs.readFileSync(path.join(SRC, file), 'utf8');

/** `prop: value` pairs of a rule body, whitespace collapsed. */
const pairs = (body: string) =>
  body
    .split(';')
    .map((decl) => decl.replace(/\s+/g, ' ').trim())
    .filter(Boolean);

/** A component selector as the family sheet would write it: `:global(x)` is `x`. */
const plain = (selector: string) => selector.replace(/:global\(([^()]*)\)/g, '$1');

/** `selector -> declarations` the family sheet makes under `.root`, per width scope. */
function sharedRules(css: string, root: string): Map<string, Set<string>> {
  const out = new Map<string, Set<string>>();
  for (const rule of cssRules(css)) {
    for (const selector of rule.selector.split(',').map((s) => s.trim())) {
      if (!selector.startsWith(`.${root} `)) continue;
      const key = selector.slice(root.length + 2);
      const decls = out.get(key) ?? new Set<string>();
      pairs(rule.body).forEach((pair) => decls.add(pair));
      out.set(key, decls);
    }
  }
  return out;
}

/** `selector { prop: value }` of `componentCss` that `shared` already declares. */
function restated(componentCss: string, shared: Map<string, Set<string>>): string[] {
  const hits: string[] = [];
  for (const rule of cssRules(componentCss)) {
    const selectors = rule.selector.split(',').map((s) => plain(s.trim()));
    for (const pair of pairs(rule.body)) {
      // A declaration is restated when the sheet already gives it to every selector of the rule.
      if (selectors.every((selector) => shared.get(selector)?.has(pair))) {
        hits.push(`${selectors.join(', ')} { ${pair} }`);
      }
    }
  }
  return hits;
}

/** The rules outside any at-rule, and the rules inside one, compared like with like. */
const scopes = (css: string) => {
  const base = atEveryWidth(css);
  return { base, narrow: css.replace(base, '') };
};

function restatedInFamily(componentSource: string, sheetCss: string, root: string): string[] {
  const component = styleOf(componentSource);
  const sheet = styleOf(sheetCss);
  const narrowComponent = [...component.matchAll(/@media[^{]*\{((?:[^{}]*\{[^{}]*\})*)\s*\}/g)]
    .map((m) => m[1] ?? '')
    .join('\n');
  const narrowSheet = [...sheet.matchAll(/@media[^{]*\{((?:[^{}]*\{[^{}]*\})*)\s*\}/g)]
    .map((m) => m[1] ?? '')
    .join('\n');
  return [
    ...restated(scopes(component).base, sharedRules(scopes(sheet).base, root)),
    ...restated(narrowComponent, sharedRules(narrowSheet, root)).map((hit) => `@media ${hit}`),
  ];
}

/** Held for the UX audit (FE-3 splits it into prompt cards); its two restated declarations go then. */
const HELD = ['components/settings/PromptSettings.svelte'];

const PANELS = walkSource(path.join(SRC, 'components/settings'), /\.svelte$/).filter(
  (file) => !HELD.includes(rel(file))
);

describe('a settings panel keeps only what differs from its family sheet', () => {
  it.each(FAMILIES)('no .$root panel restates a declaration of $sheet', ({ root, sheet }) => {
    const sheetCss = read(sheet);
    const offenders = PANELS.filter((file) =>
      new RegExp(`class="[^"]*\\b${root}\\b`).test(fs.readFileSync(file, 'utf8'))
    ).flatMap((file) =>
      restatedInFamily(fs.readFileSync(file, 'utf8'), sheetCss, root).map(
        (hit) => `${rel(file)}: ${hit}`
      )
    );
    expect(offenders).toEqual([]);
  });

  it('the scan sees a planted copy in every spelling, and passes a real difference', () => {
    const sheet = `.ops-panel .fields-grid { display: grid; gap: var(--space-3) var(--space-5); }
      @media (max-width: 768px) { .ops-panel .fields-grid { grid-template-columns: 1fr; } }
      .ops-panel .section .form-field { flex: 1; }`;
    const planted = (style: string) =>
      restatedInFamily(
        `<div class="x ops-panel"></div><style>${style}</style>`,
        sheet,
        'ops-panel'
      );
    expect(planted('.fields-grid { display: grid; }')).toEqual(['.fields-grid { display: grid }']);
    expect(planted('.fields-grid {\n  display:   grid;\n  margin: 0;\n}')).toHaveLength(1);
    expect(planted('.section :global(.form-field) { flex: 1; }')).toHaveLength(1);
    // A rule shared with a selector the sheet does not cover is the panel's own.
    expect(planted('.other, .fields-grid { gap: var(--space-3) var(--space-5); }')).toEqual([]);
    expect(
      planted('@media (max-width: 768px) { .fields-grid { grid-template-columns: 1fr; } }')
    ).toEqual(['@media .fields-grid { grid-template-columns: 1fr }']);
    // A different value, or the same declaration at another width, is the panel's own.
    expect(planted('.fields-grid { display: flex; }')).toEqual([]);
    expect(planted('.fields-grid { grid-template-columns: 1fr; }')).toEqual([]);
  });
});

/** `.link-btn-inline` rebuilt by hand: no fill, the text's own font, underlined, a full-height target. */
const isInlineLinkButton = (body: string) =>
  /background:\s*none/.test(body) &&
  /font:\s*inherit/.test(body) &&
  /text-decoration:\s*underline/.test(body) &&
  /min-block-size:\s*var\(--target-min\)/.test(body);

describe('shared utility classes have one definition', () => {
  const sources = walkSource(SRC, /\.(svelte|css)$/);
  const definers = (className: string) =>
    sources
      .filter((file) =>
        cssRules(styleOf(fs.readFileSync(file, 'utf8'))).some((rule) =>
          rule.selector.split(',').some((selector) => selector.trim() === `.${className}`)
        )
      )
      .map(rel);

  it('.settings-radio-card is drawn only by styles/settings-shared.css', () => {
    expect(definers('settings-radio-card')).toEqual(['styles/settings-shared.css']);
  });

  it('no component rebuilds the in-sentence link button of styles/utilities.css', () => {
    const rebuilt = sources
      .filter((file) => rel(file) !== 'styles/utilities.css')
      .filter((file) =>
        cssRules(styleOf(fs.readFileSync(file, 'utf8'))).some((rule) =>
          isInlineLinkButton(rule.body)
        )
      )
      .map(rel);
    expect(rebuilt).toEqual([]);
  });

  it('the link-button scan matches each spelling and ignores a plain underlined link', () => {
    const target = 'min-block-size: var(--target-min);';
    expect(
      isInlineLinkButton(`${target} background: none; font: inherit; text-decoration: underline;`)
    ).toBe(true);
    expect(
      isInlineLinkButton(
        'font:inherit;\n  text-decoration:underline;\n  background:none;\n  min-block-size:var(--target-min)'
      )
    ).toBe(true);
    expect(isInlineLinkButton('background: none; text-decoration: underline;')).toBe(false);
  });
});
