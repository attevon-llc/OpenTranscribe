import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/svelte';
import { vi } from 'vitest';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import ProcessingDetailsModal from './ProcessingDetailsModal.svelte';
import {
  initialSystemStats,
  type DiarizationModelStats,
  type SystemStats,
} from '$lib/settings/adminLoaders';

function statsWithDiarization(diarization: DiarizationModelStats): SystemStats {
  const base = initialSystemStats((key) => key);
  return { ...base, models: { ...base.models, diarization } };
}

function diarizationModel(overrides: Partial<DiarizationModelStats> = {}): DiarizationModelStats {
  return {
    name: 'pyannote/speaker-diarization-community-1',
    description: 'ot-engine (speakrs, community-1)',
    purpose: 'Speaker Identification & Segmentation',
    effective_backend: 'ot-engine',
    refusing: false,
    ...overrides,
  };
}

function open(diarization: DiarizationModelStats) {
  render(ProcessingDetailsModal, {
    isOpen: true,
    section: 'models',
    stats: statsWithDiarization(diarization),
  });
}

describe('ProcessingDetailsModal - diarization engine', () => {
  it('names the engine from its stable code, with no configured-vs-effective rows', () => {
    open(diarizationModel());

    expect(screen.getByText('settings.statistics.diarEngine.otEngine')).toBeInTheDocument();
    expect(screen.getByText('settings.statistics.modelPurpose.diarization')).toBeInTheDocument();
    expect(screen.queryByText('settings.statistics.diarizationConfigured')).not.toBeInTheDocument();
    expect(screen.queryByText('settings.statistics.diarizationNotReady')).not.toBeInTheDocument();
  });

  it('warns when the engine cannot serve', () => {
    open(diarizationModel({ refusing: true }));

    expect(screen.getByText('settings.statistics.diarizationNotReady')).toBeInTheDocument();
  });

  it('keeps the server description for an engine code this build does not know', () => {
    open(diarizationModel({ effective_backend: 'future', description: 'Future engine' }));

    expect(screen.getAllByText('Future engine').length).toBeGreaterThan(0);
  });
});
