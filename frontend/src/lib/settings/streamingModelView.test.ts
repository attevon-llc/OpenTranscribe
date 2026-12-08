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
};

describe('streamingRowView', () => {
  it('offers the licence while it is not accepted', () => {
    const view = streamingRowView(base);
    expect(view.status).toBe('licenceNeeded');
    expect(view.statusKey).toBe('settings.localModels.licence.required');
    expect(view.showReviewLicence).toBe(true);
    expect(view.showInstallHint).toBe(false);
  });

  it('says how to install a model whose licence is accepted but the engine does not run', () => {
    const view = streamingRowView({ ...base, licence_accepted: true });
    expect(view.status).toBe('installPending');
    expect(view.showReviewLicence).toBe(false);
    expect(view.showInstallHint).toBe(true);
  });

  it('shows a model the engine runs live sessions on as serving', () => {
    const view = streamingRowView({ ...base, licence_accepted: true, serving: true });
    expect(view.status).toBe('serving');
    expect(view.variant).toBe('success');
    expect(view.showInstallHint).toBe(false);
  });

  it('does not claim a model is missing when the engine could not be asked', () => {
    const view = streamingRowView({ ...base, licence_accepted: true, serving: null });
    expect(view.status).toBe('unknown');
    expect(view.statusKey).toBe('settings.localModels.streaming.status.unknown');
  });
});
