import { describe, expect, it } from 'vitest';
import type { StreamingModelEntry } from '$lib/api/localModels';
import { streamingRowView } from './streamingModelView';

const base: StreamingModelEntry = {
  id: 'nemotron-speech-streaming-en-0_6b',
  display_name: 'Nemotron Speech Streaming EN 0.6B',
  approx_bytes: 2_473_067_907,
  multilingual: false,
  language_count: 1,
  licence_id: 'nvidia-open-model-license',
  licence_name: 'NVIDIA Open Model License',
  licence_url:
    'https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/',
  model_card_url: 'https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b',
  licence_acceptance_required: true,
  licence_accepted: false,
  licence_version: 'a'.repeat(64),
  serving: false,
  installed: false,
  install: null,
};

describe('streamingRowView', () => {
  it('offers the licence while it is not accepted, and no Install', () => {
    const view = streamingRowView(base);
    expect(view.status).toBe('licenceNeeded');
    expect(view.statusKey).toBe('settings.localModels.licence.required');
    expect(view.showReviewLicence).toBe(true);
    expect(view.showInstall).toBe(false);
  });

  it('offers Install once the licence is accepted and the engine has not installed it', () => {
    const view = streamingRowView({ ...base, licence_accepted: true });
    expect(view.status).toBe('notInstalled');
    expect(view.showReviewLicence).toBe(false);
    expect(view.showInstall).toBe(true);
  });

  it('shows progress and Cancel while the engine installs it', () => {
    const view = streamingRowView({
      ...base,
      licence_accepted: true,
      install: {
        model_id: base.id,
        status: 'pulling',
        bytes_done: 1,
        bytes_total: 4,
        percent: 25,
        error_code: null,
      },
    });
    expect(view.status).toBe('installing');
    expect(view.showCancel).toBe(true);
    expect(view.showInstall).toBe(false);
    expect(view.percent).toBe(25);
  });

  it('says an installed model the engine does not run yet needs a restart', () => {
    const view = streamingRowView({ ...base, licence_accepted: true, installed: true });
    expect(view.status).toBe('installedNotServed');
    expect(view.showRestartHint).toBe(true);
    expect(view.showInstall).toBe(false);
    expect(view.showUninstall).toBe(true);
  });

  it('offers no Remove for a model live sessions run on, or one not installed', () => {
    const accepted = { ...base, licence_accepted: true };
    expect(streamingRowView({ ...accepted, installed: true, serving: true }).showUninstall).toBe(
      false
    );
    expect(streamingRowView(accepted).showUninstall).toBe(false);
  });

  it('shows a failed install by its code', () => {
    const view = streamingRowView({
      ...base,
      licence_accepted: true,
      install: {
        model_id: base.id,
        status: 'failed',
        bytes_done: 0,
        bytes_total: 4,
        percent: 0,
        error_code: 'install_download_failed',
      },
    });
    expect(view.errorKey).toBe('settings.localModels.error.install_download_failed');
    expect(view.showInstall).toBe(true);
  });

  it('shows a model the engine runs live sessions on as serving', () => {
    const view = streamingRowView({ ...base, licence_accepted: true, serving: true });
    expect(view.status).toBe('serving');
    expect(view.variant).toBe('success');
    expect(view.showInstall).toBe(false);
  });

  it('does not claim a model is missing when the engine could not be asked', () => {
    const view = streamingRowView({ ...base, licence_accepted: true, serving: null });
    expect(view.status).toBe('unknown');
    expect(view.statusKey).toBe('settings.localModels.streaming.status.unknown');
    expect(view.showInstall).toBe(false);
  });
});
