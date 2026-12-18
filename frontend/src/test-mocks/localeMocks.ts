/**
 * Factories for the `$stores/app/locale` module mock. `vi.mock` is hoisted and must stay in each
 * test file; the factory bodies live here: `vi.mock('$stores/app/locale', async () =>
 * (await import('$testMocks/localeMocks')).englishLocale())`.
 */
import { readable } from 'svelte/store';
import en from '$lib/i18n/locales/en.json';

const english = en as Record<string, string>;

/**
 * Real English strings with `{{var}}` interpolation; falls back to the key (and, with
 * `plurals`, to `<key>_one` / `<key>_other` by `vars.count`). `code` is the `locale` store value;
 * `null` omits the store for components that never read it.
 */
export const englishLocale = (options: { code?: string | null; plurals?: boolean } = {}) => {
  const { code = 'en', plurals = false } = options;
  const t = (key: string, vars?: Record<string, unknown>) =>
    Object.entries(vars ?? {}).reduce(
      (text, [name, value]) => text.replace(`{{${name}}}`, String(value)),
      english[key] ??
        (plurals ? english[`${key}_${vars?.count === 1 ? 'one' : 'other'}`] : undefined) ??
        key
    );
  return code === null ? { t: readable(t) } : { t: readable(t), locale: readable(code) };
};

/**
 * Real English strings where a `{{var}}` that has no value renders as an empty string rather than
 * staying in the text.
 */
export const englishLocaleBlankingGaps = () => {
  const t = (key: string, vars: Record<string, unknown> = {}) =>
    (english[key] ?? key).replace(/\{\{(\w+)\}\}/g, (_match, name: string) =>
      String(vars[name] ?? '')
    );
  return { t: readable(t), locale: readable('en') };
};

/** Real English strings, no interpolation. */
export const englishLookupLocale = () => ({
  t: readable((key: string) => english[key] ?? key),
});

/**
 * Returns the key followed by the JSON of the options, so tests can assert the params passed.
 * `code` is the `locale` store value; `null` omits the store for components that never read it.
 */
export const keyWithOptionsLocale = (options: { code?: string | null } = {}) => {
  const { code = null } = options;
  const t = readable((key: string, opts?: Record<string, unknown>) =>
    opts ? `${key} ${JSON.stringify(opts)}` : key
  );
  return code === null ? { t } : { t, locale: readable(code) };
};

/** Returns the key immediately followed by the JSON of the vars. */
export const keyWithVarsLocale = () => {
  const t = (key: string, vars?: Record<string, unknown>) =>
    vars ? `${key}${JSON.stringify(vars)}` : key;
  return { t: { subscribe: (run: (v: typeof t) => void) => (run(t), () => {}) } };
};

/**
 * Identity translator: returns the i18n key whatever vars it is given, so assertions match on the
 * key. `code` is the `locale` store value; `null` omits the store for components that never read it.
 */
export const keyLocale = (options: { code?: string | null } = {}) => {
  const { code = null } = options;
  const t = readable((key: string) => key);
  return code === null ? { t } : { t, locale: readable(code) };
};

/** `keyLocale` with the `locale` store set to 'en', for pages that format language names. */
export const keyLocaleEn = () => keyLocale({ code: 'en' });

/**
 * Returns `key:{json}` when vars are given, else the key, and exposes `locale` as 'en'. Hand-rolled
 * store contract (`subscribe` only), as the components under test read it.
 */
export const keyColonVarsLocale = () => {
  const t = (key: string, params?: Record<string, unknown>) =>
    params ? `${key}:${JSON.stringify(params)}` : key;
  return {
    locale: { subscribe: (run: (value: string) => void) => (run('en'), () => {}) },
    t: { subscribe: (run: (value: typeof t) => void) => (run(t), () => {}) },
  };
};
