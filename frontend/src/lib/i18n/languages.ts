export interface Language {
  code: string;
  name: string;
  nativeName: string;
  direction: 'ltr' | 'rtl';
}

// Kept in sync with the backend's `LLM_OUTPUT_LANGUAGES` (core/constants.py) — `it` (Italian)
// was the one language present there but missing here; closed as a follow-on to #453/ML4
// (which scoped its addition to the nl/ko/ar gap specifically). All 12 backend
// LLM_OUTPUT_LANGUAGES are now represented (see backend/app/services/CLAUDE.md's LLM
// features section for the full list).
export const SUPPORTED_LANGUAGES: Language[] = [
  { code: 'en', name: 'English', nativeName: 'English', direction: 'ltr' },
  { code: 'es', name: 'Spanish', nativeName: 'Español', direction: 'ltr' },
  { code: 'fr', name: 'French', nativeName: 'Français', direction: 'ltr' },
  { code: 'de', name: 'German', nativeName: 'Deutsch', direction: 'ltr' },
  { code: 'it', name: 'Italian', nativeName: 'Italiano', direction: 'ltr' },
  { code: 'pt', name: 'Portuguese', nativeName: 'Português', direction: 'ltr' },
  { code: 'nl', name: 'Dutch', nativeName: 'Nederlands', direction: 'ltr' },
  { code: 'zh', name: 'Chinese', nativeName: '中文', direction: 'ltr' },
  { code: 'ja', name: 'Japanese', nativeName: '日本語', direction: 'ltr' },
  { code: 'ko', name: 'Korean', nativeName: '한국어', direction: 'ltr' },
  { code: 'ru', name: 'Russian', nativeName: 'Русский', direction: 'ltr' },
  { code: 'ar', name: 'Arabic', nativeName: 'العربية', direction: 'rtl' },
];

export const DEFAULT_LANGUAGE = 'en';

/**
 * English is the authored source; every other locale is machine-translated with no human
 * review (owner decision 2026-11-08), and the language picker says so.
 */
export function isMachineTranslated(code: string): boolean {
  return code !== DEFAULT_LANGUAGE;
}

export function isValidLanguageCode(code: string): boolean {
  return SUPPORTED_LANGUAGES.some((lang) => lang.code === code);
}

/**
 * Reading direction for a locale code (#453/ML4 — Arabic RTL support).
 *
 * Falls back to `'ltr'` for an unknown/invalid code rather than throwing: this is read
 * on every locale change (`$stores/app/locale.ts`) to set `<html dir>`, and a diagnostic-only
 * failure there must not leave the document direction unset.
 */
export function getLanguageDirection(code: string): 'ltr' | 'rtl' {
  return SUPPORTED_LANGUAGES.find((lang) => lang.code === code)?.direction ?? 'ltr';
}
