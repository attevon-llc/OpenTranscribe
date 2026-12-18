/**
 * In Arabic the statistics printed "GB 12.00" and "%0": sizes, units and the GPU name are
 * technical values that must read left to right inside right-to-left labels. jsdom does no
 * bidi layout, so the rule is read from the markup: each value after a label sits in a
 * `<bdi dir="ltr">`.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it, expect } from 'vitest';
import { withoutWhitespace } from '$testMocks/svelteAst';

/** Markup with the whitespace removed, so a value may sit on the line after its label. */
const markup = withoutWhitespace(
  readFileSync(resolve(__dirname, 'SystemStatisticsPanel.svelte'), 'utf8').split('<style>')[0] ?? ''
);

describe('SystemStatisticsPanel values in right-to-left languages', () => {
  it('isolates every labelled size, GPU and utilisation value left-to-right', () => {
    const labelled = [
      ...markup.matchAll(
        /settings\.statistics\.(?:total|used|free|gpu|gpuUtilization|gpuTemperature)'\)\}:(.{14})/g
      ),
    ];
    expect(labelled.length).toBeGreaterThanOrEqual(7);
    for (const match of labelled) expect(match[1], match[0]).toBe('<bdidir="ltr">');
  });

  it('isolates the memory "used / total" pair and the success rate', () => {
    expect(markup).toMatch(/<bdidir="ltr">\{stats\.system\?\.memory\?\.used/);
    expect(markup).toMatch(/<bdidir="ltr">\{stats\.tasks\?\.success_rate\|\|0\}%<\/bdi>/);
  });
});
