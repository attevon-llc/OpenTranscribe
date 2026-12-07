import { describe, it, expect } from 'vitest';
import type { LocalEndpointStatus, ProviderDefaults } from '$lib/api/llmSettings';
import {
  SCHEMA_DEFAULT_MAX_TOKENS,
  awsFields,
  blankForm,
  buildPayload,
  discoveryExpanded,
  formForProvider,
  formatModelSize,
  isConnectStepValid,
  isConnectionTestValid,
  isFormValid,
  isModelStepValid,
  showsDiscovery,
  testCredentialFields,
  testFingerprint,
  type LLMFormData,
} from './llmConfigForm';

const prov = (o: Partial<ProviderDefaults>) =>
  ({
    credential_kind: 'none',
    supports_custom_url: false,
    requires_api_key: false,
    ...o,
  }) as ProviderDefaults;
const form = (o: Partial<LLMFormData>): LLMFormData => ({ ...blankForm(), ...o });
const ep = (reachable: boolean) => ({ reachable }) as LocalEndpointStatus;
const keyed = prov({ credential_kind: 'api_key', requires_api_key: true });
const aws = prov({ credential_kind: 'aws' });
const withOptions = (required: boolean) =>
  ({
    ...prov({ credential_kind: 'gcp_adc' as ProviderDefaults['credential_kind'] }),
    options: [{ name: 'project_id', label_key: 'l', help_key: 'h', required }],
  }) as ProviderDefaults;

describe('blankForm / formForProvider', () => {
  it('starts from the schema context window, not a bare literal', () => {
    expect(blankForm().max_tokens).toBe(SCHEMA_DEFAULT_MAX_TOKENS);
    expect(blankForm().provider).toBe('');
  });
  it('seeds a chosen provider from its catalog entry and nothing from a previous one', () => {
    const f = formForProvider(
      {
        ...prov({}),
        provider: 'openai',
        default_base_url: 'https://api.example/v1',
        default_model: 'm1',
        max_context_length: 128000,
        options: [
          { name: 'region', label_key: 'l', help_key: 'h', required: false, default: 'global' },
        ],
      } as ProviderDefaults,
      'My name'
    );
    expect(f).toMatchObject({
      name: 'My name',
      provider: 'openai',
      base_url: 'https://api.example/v1',
      model_name: 'm1',
      max_tokens: 128000,
      api_key: '',
      provider_options: { region: 'global' },
    });
  });
  it('falls back to the schema window when the catalog has none', () => {
    expect(formForProvider(prov({ provider: 'custom' })).max_tokens).toBe(
      SCHEMA_DEFAULT_MAX_TOKENS
    );
  });
});

describe('isConnectStepValid / isFormValid', () => {
  const ok = form({ name: 'n', provider: 'openai', model_name: 'm', api_key: 'k' });
  it('needs a name, a provider and its catalog entry', () => {
    expect(isFormValid(ok, keyed, false)).toBe(true);
    expect(isConnectStepValid({ ...ok, name: ' ' }, keyed, false)).toBe(false);
    expect(isConnectStepValid(ok, undefined, false)).toBe(false);
  });
  it('needs a model and a context window inside the server bounds to pass the model step', () => {
    expect(isModelStepValid(ok)).toBe(true);
    expect(isModelStepValid({ ...ok, model_name: ' ' })).toBe(false);
    expect(isModelStepValid({ ...ok, max_tokens: 100 })).toBe(false);
    expect(isModelStepValid({ ...ok, max_tokens: 3_000_000 })).toBe(false);
  });
  it('requires an API key only for a NEW configuration', () => {
    const noKey = { ...ok, api_key: '' };
    expect(isConnectStepValid(noKey, keyed, false)).toBe(false);
    expect(isConnectStepValid(noKey, keyed, true)).toBe(true);
  });
  it('does not require a key from a provider whose key is optional or absent', () => {
    expect(
      isConnectStepValid({ ...ok, api_key: '' }, prov({ credential_kind: 'api_key' }), false)
    ).toBe(true);
  });
  it('requires a base URL where the provider supports one', () => {
    expect(isConnectStepValid(ok, prov({ supports_custom_url: true }), false)).toBe(false);
    expect(
      isConnectStepValid(
        { ...ok, base_url: 'http://x' },
        prov({ supports_custom_url: true }),
        false
      )
    ).toBe(true);
  });
  it('rejects half an AWS key pair for the aws credential kind only', () => {
    const half = form({ name: 'n', provider: 'bedrock', aws_access_key_id: 'AK' });
    expect(isConnectStepValid(half, aws, false)).toBe(false);
    expect(isConnectStepValid(half, prov({}), false)).toBe(true);
  });
  it('requires an option the catalog marks required', () => {
    const f = form({ name: 'n', provider: 'x' });
    expect(isConnectStepValid(f, withOptions(true), false)).toBe(false);
    expect(
      isConnectStepValid({ ...f, provider_options: { project_id: 'p' } }, withOptions(true), false)
    ).toBe(true);
    expect(isConnectStepValid(f, withOptions(false), false)).toBe(true);
  });
});

describe('isConnectionTestValid', () => {
  it('lets an edit test with the stored key but a new config must type one', () => {
    const f = form({ provider: 'openai', model_name: 'm' });
    expect(isConnectionTestValid(f, keyed, true)).toBe(true);
    expect(isConnectionTestValid(f, keyed, false)).toBe(false);
    expect(isConnectionTestValid({ ...f, api_key: 'k' }, keyed, false)).toBe(true);
  });
  it('needs a base URL where the provider takes one, and a model', () => {
    const p = prov({ supports_custom_url: true });
    expect(isConnectionTestValid(form({ provider: 'x', model_name: 'm' }), p, false)).toBe(false);
    expect(
      isConnectionTestValid(
        form({ provider: 'x', model_name: 'm', base_url: 'http://u' }),
        p,
        false
      )
    ).toBe(true);
    expect(isConnectionTestValid(form({ provider: 'x', model_name: ' ' }), prov({}), false)).toBe(
      false
    );
  });
});

describe('payload building', () => {
  it('sends no AWS fields for a provider without AWS credentials', () => {
    const p = buildPayload(form({ provider: 'openai', aws_access_key_id: 'AK' }), false, keyed);
    expect(Object.keys(p).some((k) => k.startsWith('aws_') || k === 'clear_aws_credentials')).toBe(
      false
    );
    expect(p).not.toHaveProperty('provider_options');
  });
  it('sends only non-blank, trimmed credentials for the aws kind', () => {
    const f = form({
      provider: 'bedrock',
      aws_region: 'r',
      aws_access_key_id: ' AK ',
      aws_secret_access_key: ' ',
    });
    expect(awsFields(f)).toEqual({ aws_access_key_id: 'AK' });
    expect(buildPayload(f, false, aws)).toMatchObject({ aws_region: 'r', aws_access_key_id: 'AK' });
  });
  it('omits a blank api_key so the server keeps the stored one', () => {
    for (const blank of ['', '  ']) {
      expect(
        buildPayload(form({ provider: 'openai', api_key: blank }), true, keyed)
      ).not.toHaveProperty('api_key');
    }
    expect(
      buildPayload(form({ provider: 'openai', api_key: ' sk-new ' }), true, keyed)
    ).toMatchObject({
      api_key: 'sk-new',
    });
  });
  it('clear_aws_credentials is sent only when editing', () => {
    const f = form({ provider: 'bedrock', clear_aws_credentials: true });
    expect(buildPayload(f, true, aws)).toMatchObject({ clear_aws_credentials: true });
    expect(buildPayload(f, false, aws)).not.toHaveProperty('clear_aws_credentials');
  });
  it('sends provider_options when the catalog entry has options', () => {
    const f = form({ provider: 'x', provider_options: { project_id: 'p' } });
    expect(buildPayload(f, false, withOptions(true))).toMatchObject({
      provider_options: { project_id: 'p' },
    });
    expect(testCredentialFields(f, withOptions(true))).toEqual({
      provider_options: { project_id: 'p' },
    });
    expect(testCredentialFields(f, keyed)).toEqual({});
  });
});

describe('testFingerprint', () => {
  const base = form({ provider: 'openai', model_name: 'm', base_url: 'http://u', api_key: 'k' });
  it('changes with anything a test result depends on and with nothing else', () => {
    expect(testFingerprint({ ...base, name: 'renamed', is_shared: true, max_tokens: 5000 })).toBe(
      testFingerprint(base)
    );
    for (const changed of [
      { model_name: 'm2' },
      { base_url: 'http://other' },
      { api_key: 'k2' },
      { aws_region: 'eu-west-1' },
      { clear_aws_credentials: true },
      { provider_options: { project_id: 'p' } },
    ]) {
      expect(testFingerprint({ ...base, ...changed })).not.toBe(testFingerprint(base));
    }
  });
});

describe('formatModelSize', () => {
  it('formats gigabytes and blanks zero', () => {
    expect(formatModelSize(0)).toBe('');
    expect(formatModelSize(1.5 * 1024 ** 3)).toBe('1.5GB');
  });
});

describe('detected local servers', () => {
  it('shows while checking or when something was found', () => {
    expect(showsDiscovery(true, [])).toBe(true);
    expect(showsDiscovery(false, [])).toBe(false);
    expect(showsDiscovery(false, [ep(false)])).toBe(true);
  });
  it('expands when a server is reachable, and a user toggle wins', () => {
    expect(discoveryExpanded(false, false, [ep(true)])).toBe(true);
    expect(discoveryExpanded(false, false, [ep(false)])).toBe(false);
    expect(discoveryExpanded(true, false, [ep(true)])).toBe(false);
    expect(discoveryExpanded(true, true, [])).toBe(true);
  });
});
