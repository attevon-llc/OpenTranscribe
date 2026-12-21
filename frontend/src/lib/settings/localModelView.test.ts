import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import {
  rowView,
  errorKeyFor,
  apiErrorCode,
  formatModelBytes,
  isInstallActive,
  recommendedKey,
  LOCAL_MODEL_ERROR_CODES,
} from './localModelView';
import type { LocalModelEntry, LocalModelInstallState } from '$lib/api/localModels';

const entry = (over: Partial<LocalModelEntry> = {}): LocalModelEntry => ({
  id: 'small',
  display_name: 'small',
  repo_id: 'Systran/faster-whisper-small',
  approx_bytes: 485_000_000,
  vram_hint_gb: 2,
  language_support: 'multilingual',
  supports_translation: true,
  is_default: false,
  family: 'whisper',
  language_count: 99,
  timestamp_grid_ms: 20,
  licence_id: 'MIT',
  licence_url: 'https://example.com/licence',
  commercial_use: true,
  restricted: false,
  recommended_for: [],
  licence_acceptance_required: false,
  licence_accepted: true,
  licence_version: null,
  installed: false,
  served: false,
  install: null,
  is_active: false,
  precision_pending: false,
  ...over,
});

const job = (over: Partial<LocalModelInstallState> = {}): LocalModelInstallState => ({
  model_id: 'small',
  status: 'pulling',
  bytes_done: 100,
  bytes_total: 400,
  percent: 25,
  error_code: null,
  ...over,
});

describe('rowView', () => {
  it('offers Install and Download and use for a Whisper model the engine has not installed', () => {
    const v = rowView(entry(), null);
    expect(v.status).toBe('notInstalled');
    expect(v.showInstall).toBe(true);
    expect(v.installDisabled).toBe(false);
    expect(v.showActivate).toBe(true);
    expect(v.activateInstalls).toBe(true);
    expect(v.activateDisabled).toBe(false);
    expect(v.showCancel).toBe(false);
    expect(v.showRestartHint).toBe(false);
  });

  it('disables Download and use while another model installs or the engine cannot be asked', () => {
    expect(rowView(entry(), 'tiny').activateDisabled).toBe(true);
    expect(rowView(entry(), null, { engineReachable: false }).activateDisabled).toBe(true);
  });

  it('offers no Download and use before the licence is accepted', () => {
    const v = rowView(entry({ licence_acceptance_required: true, licence_accepted: false }), null);
    expect(v.activateInstalls).toBe(false);
    expect(v.activateDisabled).toBe(true);
  });

  it('enables Set active only for a model the engine serves', () => {
    const v = rowView(entry({ installed: true, served: true }), null);
    expect(v.status).toBe('installed');
    expect(v.showInstall).toBe(false);
    expect(v.activateInstalls).toBe(false);
    expect(v.activateDisabled).toBe(false);
  });

  it('says a model installed since the engine started needs a restart, and cannot be set active', () => {
    const v = rowView(entry({ installed: true, served: false }), null);
    expect(v.status).toBe('installedNotServed');
    expect(v.showRestartHint).toBe(true);
    expect(v.showInstall).toBe(false);
    expect(v.activateDisabled).toBe(true);
  });

  it('offers no Set active on a Parakeet model: only Whisper can be the pinned model', () => {
    const v = rowView(
      entry({ id: 'parakeet-tdt-0.6b-v3', family: 'parakeet', installed: true, served: true }),
      null
    );
    expect(v.showActivate).toBe(false);
    expect(v.status).toBe('installed');
  });

  it('marks the active model and offers nothing to activate', () => {
    const v = rowView(entry({ installed: true, served: true, is_active: true }), null);
    expect(v.status).toBe('active');
    expect(v.showActivate).toBe(false);
  });

  it('shows download progress and Cancel on the model that is installing', () => {
    const v = rowView(entry({ install: job() }), 'small');
    expect(v.status).toBe('pulling');
    expect(v.percent).toBe(25);
    expect(v.showCancel).toBe(true);
    expect(v.showInstall).toBe(false);
    expect(v.activateDisabled).toBe(true);
  });

  it('shows an export (conversion) by its steps, as a percent', () => {
    const v = rowView(entry({ install: job({ status: 'exporting', percent: 40 }) }), 'small');
    expect(v.status).toBe('exporting');
    expect(v.percent).toBe(40);
    expect(v.showCancel).toBe(true);
  });

  it.each(['converting', 'verifying'] as const)(
    'treats %s as in flight with an indeterminate bar',
    (status) => {
      const v = rowView(entry({ install: job({ status, percent: 100 }) }), 'small');
      expect(v.status).toBe(status);
      expect(v.showCancel).toBe(true);
      expect(v.percent).toBeNull();
    }
  );

  it('disables Install on every other row while one install runs', () => {
    const v = rowView(entry({ id: 'base' }), 'small');
    expect(v.showInstall).toBe(true);
    expect(v.installDisabled).toBe(true);
    expect(v.showCancel).toBe(false);
  });

  it('lets a served model be activated while another one installs', () => {
    expect(
      rowView(entry({ id: 'base', installed: true, served: true }), 'small').activateDisabled
    ).toBe(false);
  });

  it("shows a failed install as the engine's code, translated, and lets the user retry", () => {
    const v = rowView(
      entry({ install: job({ status: 'failed', error_code: 'install_hash_mismatch' }) }),
      null
    );
    expect(v.errorKey).toBe('settings.localModels.error.install_hash_mismatch');
    expect(v.showInstall).toBe(true);
    expect(v.installDisabled).toBe(false);
  });

  it('shows no error for a cancelled or finished install', () => {
    expect(rowView(entry({ install: job({ status: 'cancelled' }) }), null).errorKey).toBeNull();
    expect(
      rowView(entry({ installed: true, install: job({ status: 'installed' }) }), null).errorKey
    ).toBeNull();
  });

  it('disables Install when the engine could not be asked', () => {
    expect(rowView(entry(), null, { engineReachable: false }).installDisabled).toBe(true);
  });

  it('offers Remove on an installed model that is neither the active nor the default one', () => {
    const view = rowView(entry({ installed: true, served: true }), null);
    expect(view.showUninstall).toBe(true);
    expect(view.uninstallDisabled).toBe(false);
    expect(rowView(entry({ installed: true }), 'large-v3').uninstallDisabled).toBe(true);
    expect(
      rowView(entry({ installed: true }), null, { engineReachable: false }).uninstallDisabled
    ).toBe(true);
  });

  it('never offers Remove on the active, the default, an uninstalled or an installing model', () => {
    expect(
      rowView(entry({ installed: true, served: true, is_active: true }), null).showUninstall
    ).toBe(false);
    expect(rowView(entry({ installed: true, is_default: true }), null).showUninstall).toBe(false);
    expect(rowView(entry(), null).showUninstall).toBe(false);
    expect(rowView(entry({ installed: true, install: job() }), 'small').showUninstall).toBe(false);
  });

  it('offers Review licence instead of Install while the licence is not accepted', () => {
    const v = rowView(entry({ licence_acceptance_required: true, licence_accepted: false }), null);
    expect(v.showReviewLicence).toBe(true);
    expect(v.showInstall).toBe(false);
  });
});

describe('isInstallActive', () => {
  it.each([
    ['pulling', true],
    ['converting', true],
    ['exporting', true],
    ['verifying', true],
    ['installed', false],
    ['failed', false],
    ['cancelled', false],
  ] as const)('%s -> %s', (status, expected) => {
    expect(isInstallActive(job({ status }))).toBe(expected);
  });

  it('is false with no install', () => {
    expect(isInstallActive(null)).toBe(false);
    expect(isInstallActive(undefined)).toBe(false);
  });
});

describe('errorKeyFor', () => {
  const en = JSON.parse(
    readFileSync(resolve(__dirname, '../i18n/locales/en.json'), 'utf8')
  ) as Record<string, string>;
  const sentenceFor = (code: string) => en[`settings.localModels.error.${code}`];

  it('has a sentence in en.json for every code the backend can send', () => {
    for (const code of LOCAL_MODEL_ERROR_CODES) {
      expect(sentenceFor(code), code).toEqual(expect.any(String));
      expect(errorKeyFor(code)).toBe(`settings.localModels.error.${code}`);
    }
  });

  it("lists every code the engine install and the library's routes answer with", () => {
    for (const code of [
      'install_download_failed',
      'install_hash_mismatch',
      'install_convert_failed',
      'install_failed',
      'disk_full',
      'models_dir_not_writable',
      'downloads_disabled_offline',
      'engine_unavailable',
      'model_install_in_progress',
      'unknown_local_model',
      'local_model_not_installed',
      'local_model_already_installed',
      'no_model_install',
      'licence_not_recorded',
      'gpu_worker_not_found',
      'local_asr_unavailable',
      'local_model_active',
      'local_model_required',
      'local_model_in_use',
      'local_model_store_read_only',
      'local_model_remove_failed',
    ]) {
      expect(LOCAL_MODEL_ERROR_CODES).toContain(code);
    }
  });

  it('falls back to the generic failure for an unknown or missing code', () => {
    expect(errorKeyFor('something_new')).toBe('settings.localModels.error.install_failed');
    expect(errorKeyFor(null)).toBe('settings.localModels.error.install_failed');
  });
});

describe('apiErrorCode', () => {
  it('reads detail.code from an axios-style error', () => {
    const err = { response: { data: { detail: { code: 'insufficient_disk_space' } } } };
    expect(apiErrorCode(err)).toBe('insufficient_disk_space');
  });

  it('is null for a string detail, no response or a non-object', () => {
    expect(apiErrorCode({ response: { data: { detail: 'nope' } } })).toBeNull();
    expect(apiErrorCode(new Error('x'))).toBeNull();
    expect(apiErrorCode(undefined)).toBeNull();
  });
});

describe('formatModelBytes', () => {
  it('uses megabytes below a gigabyte and gigabytes above', () => {
    expect(formatModelBytes(485_000_000, 'en')).toBe('485 MB');
    expect(formatModelBytes(3_100_000_000, 'en')).toBe('3.1 GB');
  });

  it('formats with the active locale', () => {
    expect(formatModelBytes(3_100_000_000, 'de')).toMatch(/^3,1\s?GB$/);
  });
});

describe('rowView and a licence that needs accepting (D15)', () => {
  const gated = (over: Partial<LocalModelEntry> = {}) =>
    entry({
      licence_acceptance_required: true,
      licence_accepted: false,
      licence_version: 'a'.repeat(64),
      ...over,
    });

  it('offers Review licence, not Install, until the licence is accepted', () => {
    const view = rowView(gated(), null);
    expect(view.showReviewLicence).toBe(true);
    expect(view.showInstall).toBe(false);
  });

  it('offers Install once accepted, and nothing to review', () => {
    const view = rowView(gated({ licence_accepted: true }), null);
    expect(view.showReviewLicence).toBe(false);
    expect(view.showInstall).toBe(true);
  });

  it('never asks to review a licence for a model that needs none', () => {
    expect(rowView(entry(), null).showReviewLicence).toBe(false);
  });

  it('knows the two refusal codes the server sends', () => {
    expect(errorKeyFor('licence_not_accepted')).toBe(
      'settings.localModels.error.licence_not_accepted'
    );
    expect(errorKeyFor('licence_version_changed')).toBe(
      'settings.localModels.error.licence_version_changed'
    );
  });
});

describe('rowView and a restricted (non-commercial) model (D4)', () => {
  const restricted = (over: Partial<LocalModelEntry> = {}) =>
    entry({ commercial_use: false, restricted: true, licence_id: 'CC-BY-NC-4.0', ...over });

  it('still offers Install, but asks for the licence to be acknowledged first', () => {
    const view = rowView(restricted(), null);
    expect(view.showInstall).toBe(true);
    expect(view.acknowledgeBeforeInstall).toBe(true);
  });

  it('does not ask for an acknowledgement for a commercially usable model', () => {
    expect(rowView(entry(), null).acknowledgeBeforeInstall).toBe(false);
  });

  it('knows the two refusal codes of the profile and the acknowledgement', () => {
    expect(errorKeyFor('licence_not_acknowledged')).toBe(
      'settings.localModels.error.licence_not_acknowledged'
    );
    expect(errorKeyFor('model_not_offered_in_profile')).toBe(
      'settings.localModels.error.model_not_offered_in_profile'
    );
  });
});

describe('recommendedKey', () => {
  it('maps a known task to its key and skips one this build has no label for', () => {
    expect(recommendedKey('light_gpu')).toBe('settings.localModels.recommended.light_gpu');
    expect(recommendedKey('toString')).toBeNull();
    expect(recommendedKey('quantum')).toBeNull();
  });
});
