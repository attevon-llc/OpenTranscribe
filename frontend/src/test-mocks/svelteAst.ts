/**
 * The few pieces of Svelte's parsed markup tree the static tests walk. They read the tree
 * and never the line layout, so a formatter that re-wraps a tag cannot change what they see.
 */
import { parse } from 'svelte/compiler';

export type Node = {
  type: string;
  name?: string;
  data?: string;
  start?: number;
  attributes?: Attr[];
  fragment?: { nodes: Node[] };
  [k: string]: unknown;
};
export type Attr = {
  type: string;
  name: string;
  value: true | { type: string; data?: string }[] | { type: string; data?: string };
};
export type Root = { fragment: { nodes: Node[] } };

export function parseMarkup(source: string): Root {
  return parse(source, { modern: true }) as unknown as Root;
}

export function attr(node: Node, name: string): Attr | undefined {
  return node.attributes?.find((a) => a.type === 'Attribute' && a.name === name);
}

/** The attribute's value when it is plain text, `undefined` when absent, bare or dynamic. */
export function staticText(a: Attr | undefined): string | undefined {
  if (!a || a.value === true) return undefined;
  const parts = Array.isArray(a.value) ? a.value : [a.value];
  return parts.every((p) => p.type === 'Text') ? parts.map((p) => p.data).join('') : undefined;
}

const FRAGMENT_KEYS = [
  'fragment',
  'consequent',
  'alternate',
  'body',
  'fallback',
  'pending',
  'then',
  'catch',
];

/** Each child list of a node: an element's content and every branch of a block. */
export function fragments(node: Node): Node[][] {
  const out: Node[][] = [];
  for (const key of FRAGMENT_KEYS) {
    const f = node[key] as { nodes?: Node[] } | undefined;
    if (f?.nodes) out.push(f.nodes);
  }
  return out;
}

export function children(node: Node): Node[] {
  return fragments(node).flat();
}

/** Source with every run of whitespace removed, to match a snippet however it is wrapped. */
export function withoutWhitespace(source: string): string {
  return source.replace(/\s+/g, '');
}
