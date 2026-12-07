/**
 * What the connection setup UI reads off the provider catalog (`GET /llm-settings/providers`).
 *
 * Every provider-specific affordance (which credential fields, whether a base URL is editable,
 * which model-listing route, which notes) comes from a catalog field, never from a provider
 * name: a provider the server adds appears in the picker and the form with no UI change.
 * `backend/tests/unit/test_no_provider_branches_outside_registry.py` is the server half of that
 * rule and `llmNoProviderLiterals.test.ts` the client half.
 */
import type { LLMCredentialKind, ProviderDefaults } from '$lib/api/llmSettings';

/**
 * A non-secret setting a provider's form collects beside its credential (Vertex: project id and
 * region). The catalog serves the list in `ProviderDefaults.options`; it is declared here so
 * the form renders it as soon as a provider carries one.
 */
export interface ProviderOption {
  name: string;
  /** i18n keys served by the backend catalog. */
  label_key: string;
  help_key: string;
  required: boolean;
  default?: string | null;
  suggested?: string[];
}

/**
 * Catalog fields newer than the generated contract this build was cut from. Both are optional
 * on purpose: `options` is empty for a provider with none, and `requires_admin` is absent
 * until the server sends it, which reads as "anyone may configure this provider".
 */
type CatalogProvider = ProviderDefaults & { options?: ProviderOption[]; requires_admin?: boolean };

/** The provider needs server-side setup only an administrator can do (e.g. Google Cloud credentials). */
export function requiresAdmin(provider: ProviderDefaults): boolean {
  return (provider as CatalogProvider).requires_admin === true;
}

export type ProviderGroupId = 'cloud' | 'selfHosted';

export interface ProviderGroup {
  id: ProviderGroupId;
  providers: ProviderDefaults[];
}

/** Where the provider runs, as far as the CATALOG can say before anything is saved. */
export function catalogEgress(provider: ProviderDefaults): 'local' | 'cloud' {
  return provider.base_url_hint === 'local' ? 'local' : 'cloud';
}

export function providerGroupOf(provider: ProviderDefaults): ProviderGroupId {
  return catalogEgress(provider) === 'local' ? 'selfHosted' : 'cloud';
}

/**
 * The picker's groups, each sorted by display name and filtered by `query` (matched against the
 * display name and the provider id). Empty groups are dropped. `names` maps a provider id to its
 * display name; an id with no entry is shown as itself.
 */
export function groupProviders(
  providers: ProviderDefaults[],
  query: string,
  names: Record<string, string>
): ProviderGroup[] {
  const nameOf = (p: ProviderDefaults) => names[p.provider] ?? p.provider;
  const needle = query.trim().toLowerCase();
  const matches = providers.filter(
    (p) =>
      !needle ||
      nameOf(p).toLowerCase().includes(needle) ||
      p.provider.toLowerCase().includes(needle)
  );
  const byName = (a: ProviderDefaults, b: ProviderDefaults) => nameOf(a).localeCompare(nameOf(b));
  const groups: ProviderGroup[] = [
    { id: 'cloud', providers: matches.filter((p) => providerGroupOf(p) === 'cloud').sort(byName) },
    {
      id: 'selfHosted',
      providers: matches.filter((p) => providerGroupOf(p) === 'selfHosted').sort(byName),
    },
  ];
  return groups.filter((g) => g.providers.length > 0);
}

export type KeyRequirement = 'required' | 'optional' | 'none';

export interface ConnectFields {
  apiKey: KeyRequirement;
  /** The Amazon Bedrock account fields (region and optional AWS key pair). */
  aws: boolean;
  /** An editable base URL (otherwise the catalog default is used). */
  baseUrl: boolean;
  options: ProviderOption[];
}

export function providerOptions(provider: ProviderDefaults | undefined): ProviderOption[] {
  return (provider as CatalogProvider | undefined)?.options ?? [];
}

/** The fields the Connect step shows for `provider`, from its catalog entry alone. */
export function connectFields(provider: ProviderDefaults): ConnectFields {
  const kind: LLMCredentialKind = provider.credential_kind;
  let apiKey: KeyRequirement = 'none';
  if (kind === 'api_key') apiKey = provider.requires_api_key ? 'required' : 'optional';
  return {
    apiKey,
    aws: kind === 'aws',
    baseUrl: provider.supports_custom_url,
    options: providerOptions(provider),
  };
}

/** The credential-kind hint on a provider card: a key into `llm.connections.credential.*`. */
export function credentialHintKey(kind: string): string {
  switch (kind) {
    case 'api_key':
      return 'llm.connections.credential.api_key';
    case 'aws':
      return 'llm.connections.credential.aws';
    case 'gcp_adc':
      return 'llm.connections.credential.gcp_adc';
    default:
      return 'llm.connections.credential.none';
  }
}
