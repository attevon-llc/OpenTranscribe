/**
 * The connection settings UI is driven by the provider catalog (plan section 9.6): every
 * provider-specific affordance reads a catalog field (`credential_kind`, `discovery`,
 * `supports_custom_url`, `base_url_hint`, `note_keys`, `options`), never a provider's name, so
 * a provider the server adds appears with no UI change. This is the client half of the server's
 * `test_no_provider_branches_outside_registry`: it fails on a comparison of a provider with a
 * string literal in the settings components and the libraries behind them.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { describe, it, expect } from 'vitest';

const SRC = resolve(__dirname, '../..');

function listed(dir: string, keep: (name: string) => boolean): string[] {
  return readdirSync(join(SRC, dir))
    .filter(keep)
    .map((name) => join(dir, name));
}

/** The components and libraries that draw or drive the connection form. */
const SCANNED = [
  ...listed('components/settings/llm', (n) => n.endsWith('.svelte')),
  ...listed('components/settings', (n) =>
    /^LLM(Settings|ApiKeyField|BedrockFields|LocalDiscovery)\.svelte$/.test(n)
  ),
  ...['llmCatalog', 'llmConfigForm', 'llmModels', 'llmConnectionView', 'llmTestOutcome'].map(
    (n) => `lib/settings/${n}.ts`
  ),
];

/** `provider === 'x'`, `.provider !== "x"`, `case 'x':` after `switch (provider)`, `['a','b'].includes(provider)`. */
const COMPARISON = /\bprovider\s*[!=]==?\s*['"`][\w-]+['"`]/;
const SWITCH_ON_PROVIDER = /switch\s*\(\s*[\w.]*provider\s*\)/;
const INCLUDES_PROVIDER = /\[[^\]]*['"`][\w-]+['"`][^\]]*\]\s*\.includes\(\s*[\w.]*provider\s*\)/;

function providerBranches(source: string): string[] {
  const found: string[] = [];
  source.split('\n').forEach((line, index) => {
    if (COMPARISON.test(line) || SWITCH_ON_PROVIDER.test(line) || INCLUDES_PROVIDER.test(line)) {
      found.push(`${index + 1}: ${line.trim()}`);
    }
  });
  return found;
}

describe('no provider branches in the connection UI', () => {
  it('fires on each shape of provider branch (so a clean scan means something)', () => {
    expect(providerBranches("if (formData.provider === 'bedrock') return;")).toHaveLength(1);
    expect(providerBranches('{#if config.provider !== "ollama"}')).toHaveLength(1);
    expect(providerBranches('switch (form.provider) {')).toHaveLength(1);
    expect(providerBranches("['a', 'b'].includes(form.provider)")).toHaveLength(1);
    expect(providerBranches("const kind = provider.credential_kind === 'aws';")).toEqual([]);
    expect(providerBranches('switch (provider.discovery) {')).toEqual([]);
  });

  it('scans the files that matter', () => {
    expect(SCANNED.length).toBeGreaterThan(12);
    expect(SCANNED).toContain('components/settings/LLMSettings.svelte');
    expect(SCANNED).toContain('components/settings/llm/ConnectionStepper.svelte');
  });

  it.each(SCANNED)('%s compares no provider with a string literal', (file) => {
    expect(providerBranches(readFileSync(join(SRC, file), 'utf-8'))).toEqual([]);
  });
});
