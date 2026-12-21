/**
 * What a model-library row shows and offers (issue #1246), as plain data.
 *
 * The server owns the catalog and the engine's install state; this only maps them to the controls
 * a row renders. Every error is a code translated by `settings.localModels.error.<code>`, never
 * the server's text.
 */
import type {
  CatalogProfile,
  LanguageSupport,
  ModelFamily,
  RecommendedTask,
  LocalModelEntry,
  LocalModelInstallState,
  PrecisionName,
} from '$lib/api/localModels';

/** Every code the library can show: install failures plus the refusals of its routes. */
export const LOCAL_MODEL_ERROR_CODES = [
  'install_download_failed',
  'install_hash_mismatch',
  'install_convert_failed',
  'install_failed',
  'disk_full',
  'models_dir_not_writable',
  'downloads_disabled_offline',
  'engine_unavailable',
  'model_install_in_progress',
  'local_model_already_installed',
  'no_model_install',
  'unknown_local_model',
  'local_model_not_installed',
  'local_model_not_pinnable',
  'gpu_worker_not_found',
  'local_asr_unavailable',
  'licence_not_accepted',
  'licence_version_changed',
  'licence_not_acknowledged',
  'licence_not_recorded',
  'model_not_offered_in_profile',
  'local_model_not_served',
  'local_model_active',
  'local_model_required',
  'local_model_in_use',
  'local_model_store_read_only',
  'local_model_remove_failed',
  'precision_unsupported',
] as const;

const FALLBACK_CODE = 'install_failed';

export function errorKeyFor(code: string | null | undefined): string {
  const known = (LOCAL_MODEL_ERROR_CODES as readonly string[]).includes(code ?? '');
  return `settings.localModels.error.${known ? code : FALLBACK_CODE}`;
}

/** `detail.code` of an API error body, or null (a string detail has no code). */
export function apiErrorCode(err: unknown): string | null {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (detail && typeof detail === 'object') {
    const code = (detail as { code?: unknown }).code;
    if (typeof code === 'string') return code;
  }
  return null;
}

const IN_FLIGHT = new Set(['pulling', 'converting', 'exporting', 'verifying']);

/** Whether an install is running (a step before installed, failed or cancelled). */
export function isInstallActive(state: LocalModelInstallState | null | undefined): boolean {
  return !!state && IN_FLIGHT.has(state.status);
}

export type RowStatus =
  | 'active'
  | 'pulling'
  | 'converting'
  | 'exporting'
  | 'verifying'
  | 'installed'
  | 'installedNotServed'
  | 'notInstalled';

/** Literal keys (no key is built from a variable: `keyMaps.test.ts`). */
export const STATUS_KEYS: Record<RowStatus, string> = {
  active: 'settings.localModels.status.active',
  pulling: 'settings.localModels.status.downloading',
  converting: 'settings.localModels.status.converting',
  exporting: 'settings.localModels.status.exporting',
  verifying: 'settings.localModels.status.verifying',
  installed: 'settings.localModels.status.installed',
  installedNotServed: 'settings.localModels.status.installedNotServed',
  notInstalled: 'settings.localModels.status.notInstalled',
};

export const LANGUAGE_KEYS: Record<LanguageSupport, string> = {
  multilingual: 'settings.localModels.language.multilingual',
  english_only: 'settings.localModels.language.english_only',
  english_optimized: 'settings.localModels.language.english_optimized',
};

/** Literal keys (no key is built from a variable: `keyMaps.test.ts`). */
export const FAMILY_KEYS: Record<ModelFamily, string> = {
  whisper: 'settings.localModels.family.whisper',
  parakeet: 'settings.localModels.family.parakeet',
};

/** Literal keys (no key is built from a variable: `keyMaps.test.ts`). */
const RECOMMENDED_KEYS: Record<RecommendedTask, string> = {
  speed: 'settings.localModels.recommended.speed',
  multilingual: 'settings.localModels.recommended.multilingual',
  translation: 'settings.localModels.recommended.translation',
  light_gpu: 'settings.localModels.recommended.light_gpu',
  cpu: 'settings.localModels.recommended.cpu',
};

/** A measurement date (`YYYY-MM-DD`, a calendar day with no zone) in the user's locale. */
export function formatMeasuredOn(isoDate: string, locale: string): string {
  const date = new Date(isoDate);
  if (Number.isNaN(date.getTime())) return isoDate;
  return new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeZone: 'UTC' }).format(date);
}

/** The contract types `recommended_for` as free strings; a task this build has no label for is skipped. */
export function recommendedKey(task: string): string | null {
  return Object.hasOwn(RECOMMENDED_KEYS, task) ? RECOMMENDED_KEYS[task as RecommendedTask] : null;
}

/** Literal keys (no key is built from a variable: `keyMaps.test.ts`). */
export const PRECISION_KEYS: Record<PrecisionName, string> = {
  fp16: 'settings.localModels.precision.fp16',
  int8: 'settings.localModels.precision.int8',
  fp32: 'settings.localModels.precision.fp32',
};

/** A measured change with its sign ("+0.18", "-450"), in the active language. */
export function signedNumber(value: number, locale: string, digits: number): string {
  return new Intl.NumberFormat(locale, {
    signDisplay: 'exceptZero',
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
}

/** Literal keys (no key is built from a variable: `keyMaps.test.ts`). */
export const PROFILE_KEYS: Record<CatalogProfile, string> = {
  self_hosted: 'settings.localModels.profile.self_hosted',
  hosted: 'settings.localModels.profile.hosted',
};

export interface RowView {
  status: RowStatus;
  /** 0-100 while downloading with a known size, else null (indeterminate bar). */
  percent: number | null;
  inFlight: boolean;
  showInstall: boolean;
  /** Non-commercial weights: Install asks for the licence to be acknowledged first. */
  acknowledgeBeforeInstall: boolean;
  /** The licence is not accepted yet: the row offers "Review licence" instead of Install. */
  showReviewLicence: boolean;
  installDisabled: boolean;
  showCancel: boolean;
  showActivate: boolean;
  activateDisabled: boolean;
  /**
   * The Whisper model is not installed but can be: its activate button downloads it and makes it
   * the active model once the engine has verified and serves it ("Download and use").
   */
  activateInstalls: boolean;
  /** Installed but not served (the engine could not add it): it serves the model after a restart. */
  showRestartHint: boolean;
  /** An installed model that is neither the active nor the default one can be removed. */
  showUninstall: boolean;
  uninstallDisabled: boolean;
  errorKey: string | null;
}

// The status of a row with no install running against it.
function restingStatus(entry: LocalModelEntry): RowStatus {
  if (entry.is_active) return 'active';
  if (entry.installed) return entry.served ? 'installed' : 'installedNotServed';
  return 'notInstalled';
}

/** Whether the licence must be accepted first, and what the row then offers instead of Install. */
function licenceGate(entry: LocalModelEntry, inFlight: boolean) {
  const needs = entry.licence_acceptance_required && !entry.licence_accepted;
  return {
    showInstall: !entry.installed && !inFlight && !needs,
    showReviewLicence: needs && !entry.installed,
  };
}

/**
 * A row's controls. `installing` is the model whose install runs now (one at a time,
 * deployment-wide); `engineReachable` false disables Install, since nothing can be asked.
 */
export function rowView(
  entry: LocalModelEntry,
  installing: string | null,
  options: { engineReachable?: boolean } = {}
): RowView {
  const job = entry.install ?? null;
  const inFlight = isInstallActive(job);
  const askable = installing === null && (options.engineReachable ?? true);
  const gate = licenceGate(entry, inFlight);
  // Only a Whisper model can be the active model; Parakeet is chosen by ASR family.
  const whisper = !entry.is_active && entry.family === 'whisper';
  const activateInstalls = whisper && gate.showInstall;

  return {
    ...progressOf(entry, job, inFlight),
    inFlight,
    ...gate,
    acknowledgeBeforeInstall: entry.restricted,
    installDisabled: !askable,
    showCancel: inFlight,
    showActivate: whisper,
    activateDisabled: activateInstalls ? !askable : !entry.served || inFlight,
    activateInstalls,
    showRestartHint: entry.installed && !entry.served && !inFlight,
    showUninstall: entry.installed && !entry.is_active && !entry.is_default && !inFlight,
    uninstallDisabled: !askable,
  };
}

/** The status, the download percentage and the failure a row shows for its install. */
function progressOf(
  entry: LocalModelEntry,
  job: LocalModelInstallState | null,
  inFlight: boolean
): Pick<RowView, 'status' | 'percent' | 'errorKey'> {
  if (!job) return { status: restingStatus(entry), percent: null, errorKey: null };
  return {
    status: inFlight ? (job.status as RowStatus) : restingStatus(entry),
    // A download counts bytes and an export (conversion) its steps; the others have no measure.
    percent:
      inFlight && (job.status === 'pulling' || job.status === 'exporting')
        ? job.percent ?? null
        : null,
    errorKey: job.status === 'failed' ? errorKeyFor(job.error_code) : null,
  };
}

/** "485 MB" / "3.1 GB" in the active language. */
export function formatModelBytes(bytes: number, locale: string): string {
  const gigabyte = bytes >= 1_000_000_000;
  const value = gigabyte ? bytes / 1_000_000_000 : bytes / 1_000_000;
  return new Intl.NumberFormat(locale, {
    style: 'unit',
    unit: gigabyte ? 'gigabyte' : 'megabyte',
    unitDisplay: 'short',
    maximumFractionDigits: gigabyte ? 1 : 0,
  }).format(value);
}
