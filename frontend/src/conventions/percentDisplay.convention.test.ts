/**
 * A percentage printed beside Arabic text rendered as "%99": the percent sign is a weak
 * character, and in a right-to-left run it can detach from its number. Every markup site that
 * prints `{value}%` must therefore put the figure in its own left-to-right run (`dir="ltr"` on
 * the element, or a `<bdi dir="ltr">` around it).
 *
 * Static, like the formatter convention: it reads every component, so a percent added anywhere
 * fails here without a render test having to mount it.
 */
import { describe, it, expect } from 'vitest';
import { attr, fragments, parseMarkup, staticText, type Node } from '$testMocks/svelteAst';

const sources = import.meta.glob(['/src/**/*.svelte', '!/src/**/*.test.ts'], {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>;

/** `<line>` of each `{expression}%` text that has no ancestor element marked `dir="ltr"`. */
export function unisolatedPercents(src: string): number[] {
  const out: number[] = [];
  const visit = (nodes: Node[], isolated: boolean): void => {
    nodes.forEach((node, i) => {
      // Attribute values and script strings are not in a fragment, so only text nodes get here.
      const afterExpression = nodes[i - 1]?.type === 'ExpressionTag';
      if (node.type === 'Text' && afterExpression && /^\s?%/.test(node.data ?? '') && !isolated) {
        out.push(src.slice(0, node.start).split('\n').length);
      }
      const ltr = isolated || staticText(attr(node, 'dir')) === 'ltr';
      for (const fragment of fragments(node)) visit(fragment, ltr);
    });
  };
  visit(parseMarkup(src).fragment.nodes, false);
  return out;
}

describe('percentages in markup are isolated left-to-right', () => {
  it('flags a bare percent and accepts an isolated one', () => {
    expect(unisolatedPercents('<span>{n}%</span>')).toEqual([1]);
    expect(unisolatedPercents('<span>({n}%)</span>')).toEqual([1]);
    expect(unisolatedPercents('<span dir="ltr">{n}%</span>')).toEqual([]);
    expect(unisolatedPercents('<p>a <bdi dir="ltr">{n}%</bdi></p>')).toEqual([]);
    expect(unisolatedPercents('<script>const s = `${n}%`;</script>')).toEqual([]);
    expect(unisolatedPercents('<i style="width: {n}%"></i>')).toEqual([]);
    // The marker and the figure need not share a line.
    expect(unisolatedPercents('<span\n  dir="ltr"\n>\n  {n}%\n</span>')).toEqual([]);
    expect(unisolatedPercents('<p>\n  {#if a}\n    {n} %\n  {/if}\n</p>')).toEqual([3]);
  });

  it('scans a real tree', () => {
    expect(Object.keys(sources).length).toBeGreaterThan(100);
  });

  it('has no unisolated {value}% in any component', () => {
    // Parsing is the slow part, so only a file that prints a percent after an expression is parsed.
    const offenders = Object.entries(sources)
      .filter(([, src]) => /\}\s?%/.test(src))
      .flatMap(([path, src]) => unisolatedPercents(src).map((line) => `${path}:${line}`));
    expect(offenders).toEqual([]);
  });
});
