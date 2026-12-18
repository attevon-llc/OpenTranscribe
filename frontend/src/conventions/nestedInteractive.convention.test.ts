/**
 * axe `nested-interactive`: an element whose ARIA role presents its children as flat text
 * (button, link, tab, checkbox, switch, radio, option, menuitem*) must not contain another
 * focusable control. Screen readers drop the inner control, and keyboard / voice users
 * cannot reach it as a separate target. The settings modal failed the e2e axe scan on this
 * (a role="button" stat card holding an InfoTip button).
 *
 * The fix pattern is the "stretched link": the card is a plain element, its real <button>
 * has an `::after` covering the card, and the inner controls sit above it with z-index.
 *
 * eslint-plugin-svelte / svelte-check have no rule for nesting (svelte's a11y checks look at
 * one element at a time), so this walks the compiled AST of every component.
 * Dynamic children inside {#if}/{#each} blocks are included. A child component (`<InfoTip>`)
 * is resolved through the parent's imports: one whose own markup renders a focusable control
 * (directly or through its children) counts as that control. The transcript row failed the
 * e2e axe scan this way (a <button> row holding `SegmentSpeakerDropdown`'s trigger button).
 *
 * Not resolved: `<svelte:component>`, and markup a child moves out of the parent at runtime
 * (a dialog portaled to <body>); such a child is named in PORTALED_ONLY with its reason.
 */
import { describe, it, expect } from 'vitest';
import { existsSync, readdirSync, readFileSync, statSync } from 'fs';
import { dirname, join, relative, resolve } from 'path';
import {
  attr,
  children,
  parseMarkup,
  staticText,
  type Node,
  type Root,
} from '$testMocks/svelteAst';

const SRC = resolve(__dirname, '..');

const ALIASES: Record<string, string> = {
  $components: join(SRC, 'components'),
  $lib: join(SRC, 'lib'),
};

type ImportNode = {
  type: string;
  source: { value: string };
  specifiers: { type: string; local: { name: string } }[];
};

/** The `.svelte` file each default import of a component's scripts points to, by local name. */
function componentImports(ast: Root, file: string): Map<string, string> {
  const out = new Map<string, string>();
  for (const key of ['instance', 'module']) {
    const script = (ast as Record<string, unknown>)[key] as
      | { content?: { body?: ImportNode[] } }
      | undefined;
    for (const node of script?.content?.body ?? []) {
      if (node.type !== 'ImportDeclaration' || !node.source.value.endsWith('.svelte')) continue;
      const [head, ...rest] = node.source.value.split('/');
      const alias = head === undefined ? undefined : ALIASES[head];
      const target = alias ? join(alias, ...rest) : resolve(dirname(file), node.source.value);
      for (const spec of node.specifiers)
        if (spec.type === 'ImportDefaultSpecifier') out.set(spec.local.name, target);
    }
  }
  return out;
}

type Parsed = { ast: Root; imports: Map<string, string> };
const parsedFiles = new Map<string, Parsed | null>();

function parseFile(file: string): Parsed | null {
  if (!parsedFiles.has(file)) {
    let parsed: Parsed | null = null;
    if (existsSync(file)) {
      try {
        const ast = parseMarkup(readFileSync(file, 'utf8'));
        parsed = { ast, imports: componentImports(ast, file) };
      } catch {
        parsed = null;
      }
    }
    parsedFiles.set(file, parsed);
  }
  return parsedFiles.get(file) ?? null;
}

const rendersControl = new Map<string, boolean>();

/** Whether the component in `file` puts a focusable control into its parent's DOM subtree. */
function componentRendersControl(file: string): boolean {
  const known = rendersControl.get(file);
  if (known !== undefined) return known;
  rendersControl.set(file, false); // an import cycle ends here
  const parsed = parseFile(file);
  let result = false;
  if (parsed) {
    const visit = (node: Node): boolean =>
      isControl(node, parsed.imports) || children(node).some(visit);
    result = parsed.ast.fragment.nodes.some(visit);
  }
  rendersControl.set(file, result);
  return result;
}

function isControl(node: Node, imports: Map<string, string>): boolean {
  if (isFocusable(node)) return true;
  if (node.type !== 'Component') return false;
  const target = imports.get(node.name ?? '');
  return target !== undefined && componentRendersControl(target);
}

/** Roles whose children are presentational in the ARIA spec. */
const FLAT_ROLES = new Set([
  'button',
  'link',
  'tab',
  'checkbox',
  'switch',
  'radio',
  'option',
  'menuitem',
  'menuitemcheckbox',
  'menuitemradio',
  'img',
  'progressbar',
  'meter',
]);

function isFocusable(node: Node): boolean {
  if (node.type !== 'RegularElement') return false;
  const tabindex = staticText(attr(node, 'tabindex'));
  if (tabindex !== undefined && tabindex !== '-1') return true;
  if (['button', 'select', 'textarea'].includes(node.name!)) return true;
  if (node.name === 'a') return attr(node, 'href') !== undefined;
  if (node.name === 'input') {
    if (staticText(attr(node, 'type')) === 'hidden' || attr(node, 'hidden')) return false;
    // display:none removes it from the tab order and the accessibility tree.
    return !/display:\s*none/.test(staticText(attr(node, 'style')) ?? '');
  }
  return false;
}

/**
 * Child components the scan reports that are not fixed yet, as `<file>::<child>`, each with
 * its reason. An entry that no longer matches fails the run, so the list only shrinks.
 */
const KNOWN: Record<string, string> = {
  'components/gallery/VirtualList.svelte::HiddenBadge':
    'not a finding: the row passes showUnhide={false}, so the badge renders no button here',
  'components/gallery/VirtualList.svelte::FileRowStatus':
    'real: the error state is a role="button" inside the row link; needs the stretched-link ' +
    'row (gallery lane, reported by FE-7 2026-12-18)',
  'components/gallery/VirtualGrid.svelte::FileRowStatus':
    'real: same error-state control inside the card link (gallery lane, reported by FE-7)',
};
const knownSeen = new Set<string>();
let scanning = '';

function findInner(node: Node, hits: string[], imports: Map<string, string>): void {
  for (const child of children(node)) {
    const key = `${scanning}::${child.name}`;
    if (child.type === 'Component' && key in KNOWN && isControl(child, imports)) {
      knownSeen.add(key);
    } else if (isControl(child, imports)) hits.push(child.name!);
    findInner(child, hits, imports);
  }
}

function scan(node: Node, found: string[], imports: Map<string, string>): void {
  if (node.type === 'RegularElement') {
    const role = staticText(attr(node, 'role'));
    const native = node.name === 'button' || (node.name === 'a' && attr(node, 'href'));
    if ((role && FLAT_ROLES.has(role)) || native) {
      const hits: string[] = [];
      findInner(node, hits, imports);
      if (hits.length)
        found.push(
          `<${node.name}${role ? ` role="${role}"` : ''}> contains <${hits.join('>, <')}>`
        );
    }
  }
  for (const child of children(node)) scan(child, found, imports);
}

function scanRoot(ast: Root, found: string[], imports = new Map<string, string>()): void {
  for (const n of ast.fragment.nodes) scan(n, found, imports);
}

function walk(dir: string, out: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) walk(full, out);
    else if (full.endsWith('.svelte')) out.push(full);
  }
  return out;
}

describe('nested interactive controls (axe nested-interactive)', () => {
  it('detects a button inside role="button" (must-fire control)', () => {
    const ast = parseMarkup('<div role="button" tabindex="0"><button>x</button></div>');
    const found: string[] = [];
    scanRoot(ast, found);
    expect(found).toHaveLength(1);
  });

  it('accepts a stretched-button card (must-stay-clean control)', () => {
    const ast = parseMarkup(
      '<div class="card"><button class="open">x</button><button>y</button></div>'
    );
    const found: string[] = [];
    scanRoot(ast, found);
    expect(found).toEqual([]);
  });

  it('detects a button rendered by a child component inside a <button>', () => {
    const host = join(SRC, 'components', 'transcript', 'Host.svelte');
    const source =
      '<script>import Trigger from "$components/settings/transcription/InfoTip.svelte";</script>' +
      '<button><Trigger /></button>';
    const ast = parseMarkup(source);
    const found: string[] = [];
    scanRoot(ast, found, componentImports(ast, host));
    expect(found).toEqual(['<button> contains <Trigger>']);
  });

  it('accepts a child component that renders no control inside a <button>', () => {
    const host = join(SRC, 'components', 'transcript', 'Host.svelte');
    const source =
      '<script>import Icon from "$components/ui/MenuIcon.svelte";</script>' +
      '<button><Icon name="dot" /></button>';
    const ast = parseMarkup(source);
    const found: string[] = [];
    scanRoot(ast, found, componentImports(ast, host));
    expect(found).toEqual([]);
  });

  it('no component nests a focusable control inside a role that flattens its children', () => {
    const problems: string[] = [];
    for (const file of walk(SRC)) {
      const rel = relative(SRC, file);
      const parsed = parseFile(file);
      if (!parsed) continue;
      const found: string[] = [];
      scanning = rel;
      scanRoot(parsed.ast, found, parsed.imports);
      scanning = '';
      problems.push(...found.map((f) => `${rel}: ${f}`));
    }
    expect(problems).toEqual([]);
    expect(Object.keys(KNOWN).filter((key) => !knownSeen.has(key))).toEqual([]);
  }, 60_000);
});
