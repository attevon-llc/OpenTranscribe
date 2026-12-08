/**
 * What the engine selector shows for each choice (plan 14.3): which engines can be picked for
 * the chosen language, and why a disabled one is disabled. The facts come from
 * `GET /api/live/engines`; this only turns them into rows, it decides nothing the server does not.
 */
import type { LiveEngineChoice, LiveEngineInfo, LiveEngineName } from '$lib/api/live';

export type DisabledReason = 'not_installed' | 'licence_needed' | 'no_slot' | 'language';

export interface EngineRow {
  choice: LiveEngineChoice;
  /** Absent for `auto`. */
  info: LiveEngineInfo | null;
  /** Why the row cannot be picked, or null when it can. */
  disabled: DisabledReason | null;
  /** Whisper-class latency: the row carries a note that text arrives later. */
  higherLatency: boolean;
}

/** i18n key of an engine's name; Parakeet and Whisper reuse the names the ASR settings already carry. */
export function engineLabelKey(choice: LiveEngineChoice): string {
  if (choice === 'parakeet') return 'settings.asrEngine.parakeet.label';
  if (choice === 'whisper') return 'settings.asrEngine.whisper.label';
  return `live.engine.${choice}`;
}

const LATENCY_KEYS: Record<LiveEngineInfo['latency_class'], string> = {
  low: 'live.engine.latency.low',
  medium: 'live.engine.latency.medium',
  high: 'live.engine.latency.high',
};

const DISABLED_KEYS: Record<DisabledReason, string> = {
  not_installed: 'live.engine.disabled.not_installed',
  licence_needed: 'live.engine.disabled.licence_needed',
  no_slot: 'live.engine.disabled.no_slot',
  language: 'live.engine.disabled.language',
};

export const latencyKey = (latency: LiveEngineInfo['latency_class']): string =>
  LATENCY_KEYS[latency];
export const disabledKey = (reason: DisabledReason): string => DISABLED_KEYS[reason];

const ORDER: readonly LiveEngineName[] = ['nvidia_streaming', 'parakeet', 'whisper'];

/**
 * The engines that can identify the language themselves. Detecting it is Whisper's job (the
 * engine's `auto` table: `auto` language resolves to Whisper only), so an engine named
 * explicitly with "Detect automatically" is refused by the engine as `engine_language`.
 */
const DETECTS_LANGUAGE: ReadonlySet<LiveEngineName> = new Set(['whisper']);

function servesLanguage(info: LiveEngineInfo, language: string): boolean {
  return language === 'auto'
    ? DETECTS_LANGUAGE.has(info.engine)
    : info.languages.includes(language);
}

function reasonFor(info: LiveEngineInfo | undefined, language: string): DisabledReason | null {
  if (!info || !info.installed) return 'not_installed';
  if (!info.licence_accepted) return 'licence_needed';
  if (info.capacity_free < 1) return 'no_slot';
  if (!servesLanguage(info, language)) return 'language';
  return null;
}

/** Auto first, then the three engines in the order the server prefers them. */
export function engineRows(engines: readonly LiveEngineInfo[], language: string): EngineRow[] {
  const rows: EngineRow[] = ORDER.map((name) => {
    const info = engines.find((e) => e.engine === name);
    return {
      choice: name,
      info: info ?? null,
      disabled: reasonFor(info, language),
      higherLatency: info?.latency_class === 'high',
    };
  });
  const anyUsable = rows.some((row) => row.disabled === null);
  return [
    {
      choice: 'auto',
      info: null,
      disabled: anyUsable ? null : 'not_installed',
      higherLatency: false,
    },
    ...rows,
  ];
}

/** True when no engine can give live text in this language (the setup card says so up front). */
export function noEngineForLanguage(engines: readonly LiveEngineInfo[], language: string): boolean {
  return !engineRows(engines, language).some(
    (row) => row.choice !== 'auto' && row.disabled === null
  );
}

/** The languages any usable engine covers, for the language picker. */
export function liveLanguages(engines: readonly LiveEngineInfo[]): string[] {
  const codes = new Set<string>();
  for (const e of engines)
    if (e.installed && e.licence_accepted) e.languages.forEach((l) => codes.add(l));
  return [...codes].sort();
}
