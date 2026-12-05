import axiosInstance from '$lib/axios';
import { SEARCH_SYNONYMS_ERROR_KEYS } from '$lib/i18n/keyMaps';

/** The saved instance-wide search synonyms (`GET/PUT /search/synonyms`, #1076). */
export interface SearchSynonyms {
  enabled: boolean;
  rules: string[];
  /** False on a managed OpenSearch domain, where the rule file cannot be placed. */
  supported: boolean;
  limits: { max_rules: number; max_rule_chars: number; max_terms_per_rule: number };
}

export async function fetchSearchSynonyms(): Promise<SearchSynonyms> {
  const res = await axiosInstance.get<SearchSynonyms>('/search/synonyms');
  return res.data;
}

export async function saveSearchSynonyms(
  enabled: boolean,
  rules: string[]
): Promise<SearchSynonyms> {
  const res = await axiosInstance.put<SearchSynonyms>('/search/synonyms', { enabled, rules });
  return res.data;
}

/** One rule per line; blank lines are dropped, the server validates the rest. */
export function parseRuleLines(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line !== '');
}

export interface SynonymsRefusal {
  key: string;
  /** 1-based rule number the server named, if the refusal is about one rule. */
  line?: number;
}

/** The refusal the server gave for a save (`detail.code` of a 409/422/503), else `undefined`. */
export function synonymsRefusal(error: unknown): SynonymsRefusal | undefined {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data
    ?.detail as { code?: unknown; line?: unknown } | undefined;
  if (typeof detail?.code !== 'string') return undefined;
  const key = SEARCH_SYNONYMS_ERROR_KEYS[detail.code];
  if (!key) return undefined;
  return { key, line: typeof detail.line === 'number' ? detail.line : undefined };
}
