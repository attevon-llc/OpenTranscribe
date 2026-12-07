import { describe, it, expect } from 'vitest';
import { ADC_PROVIDER, BEDROCK, CATALOG, CUSTOM, OLLAMA, OPENAI } from '$testMocks/llmCatalog';
import {
  catalogEgress,
  connectFields,
  credentialHintKey,
  groupProviders,
  providerGroupOf,
  providerOptions,
  requiresAdmin,
} from './llmCatalog';

const names = Object.fromEntries(CATALOG.map((p) => [p.provider, p.provider.toUpperCase()]));

describe('groupProviders', () => {
  it('puts local-hint providers under self-hosted and the rest under cloud, each sorted', () => {
    const groups = groupProviders(CATALOG, '', names);
    expect(groups.map((g) => g.id)).toEqual(['cloud', 'selfHosted']);
    expect(groups[0]?.providers.map((p) => p.provider)).toEqual([
      'bedrock',
      'brand-new',
      'openai',
      'vertex',
    ]);
    expect(groups[1]?.providers.map((p) => p.provider)).toEqual(['custom', 'ollama']);
  });
  it('filters by display name or id and drops an emptied group', () => {
    expect(groupProviders(CATALOG, 'olla', names).map((g) => g.id)).toEqual(['selfHosted']);
    expect(
      groupProviders(CATALOG, ' brand', names).flatMap((g) => g.providers.map((p) => p.provider))
    ).toEqual(['brand-new']);
    expect(groupProviders(CATALOG, 'zzz', names)).toEqual([]);
  });
  it('reads the group and the egress hint from base_url_hint alone', () => {
    expect(providerGroupOf(OLLAMA)).toBe('selfHosted');
    expect(catalogEgress(OLLAMA)).toBe('local');
    expect(providerGroupOf(BEDROCK)).toBe('cloud');
    expect(catalogEgress(OPENAI)).toBe('cloud');
  });
});

describe('connectFields', () => {
  it('derives the form from the credential kind and flags', () => {
    expect(connectFields(OPENAI)).toMatchObject({ apiKey: 'required', aws: false, baseUrl: true });
    expect(connectFields(CUSTOM)).toMatchObject({ apiKey: 'optional', baseUrl: true });
    expect(connectFields(OLLAMA)).toMatchObject({ apiKey: 'none', baseUrl: true });
    expect(connectFields(BEDROCK)).toMatchObject({ apiKey: 'none', aws: true, baseUrl: false });
  });
  it('carries the options of a provider that has them and none for one that has none', () => {
    expect(connectFields(ADC_PROVIDER)).toMatchObject({
      apiKey: 'none',
      aws: false,
      baseUrl: false,
    });
    expect(connectFields(ADC_PROVIDER).options.map((o) => o.name)).toEqual([
      'project_id',
      'region',
    ]);
    expect(providerOptions(OPENAI)).toEqual([]);
    expect(providerOptions(undefined)).toEqual([]);
  });
});

describe('requiresAdmin and credentialHintKey', () => {
  it('honours requires_admin when the catalog sends it and reads its absence as open', () => {
    expect(requiresAdmin(ADC_PROVIDER)).toBe(true);
    expect(requiresAdmin(OPENAI)).toBe(false);
  });
  it('names a hint for every credential kind and a neutral one for an unknown kind', () => {
    expect(credentialHintKey('api_key')).toBe('llm.connections.credential.api_key');
    expect(credentialHintKey('aws')).toBe('llm.connections.credential.aws');
    expect(credentialHintKey('gcp_adc')).toBe('llm.connections.credential.gcp_adc');
    expect(credentialHintKey('something-new')).toBe('llm.connections.credential.none');
  });
});
