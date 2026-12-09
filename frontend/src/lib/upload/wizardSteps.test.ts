import { describe, it, expect } from 'vitest';
import {
  applySkippedSteps,
  buildTranscriptionParams,
  defaultSteps,
  shouldOfferExtraction,
  withExtractionStep,
  withoutExtractionStep,
  type TranscriptionChoices,
  visibleSteps,
} from './wizardSteps';

import { DEFAULT_EXTRACTION_CONFIG } from '$lib/types/audioExtraction';

const video = (mb: number) => {
  const f = new File(['x'], 'v.mp4', { type: 'video/mp4' });
  Object.defineProperty(f, 'size', { value: mb * 1024 * 1024 });
  return f;
};

const NOTICE = { key: 'us-biometric-release' as const, version: '1', sha256: 'a'.repeat(64) };

describe('wizard steps', () => {
  it('inserts and removes the extraction step right after media', () => {
    const withIt = withExtractionStep(defaultSteps());
    expect(withIt.map((s) => s.id).slice(0, 3)).toEqual(['media', 'extraction', 'tags']);
    expect(withoutExtractionStep(withIt)).toEqual(defaultSteps());
  });

  it('never puts an undefined step in the list when there is no media step to follow', () => {
    const steps = withExtractionStep([]);
    expect(steps.map((s) => s?.id)).toEqual(['extraction']);
  });

  it('re-skips only optional steps', () => {
    const out = applySkippedSteps(defaultSteps(), ['tags', 'model']);
    expect(out.find((s) => s.id === 'tags')?.skipped).toBe(true);
    expect(out.find((s) => s.id === 'model')?.skipped).toBe(false);
  });

  it('offers extraction only for large videos with auto-extract on', () => {
    const on = { auto_extract_enabled: true, extraction_threshold_mb: 100 } as never;
    expect(shouldOfferExtraction(video(150), on)).toBe(true);
    expect(shouldOfferExtraction(video(50), on)).toBe(false);
    expect(
      shouldOfferExtraction(video(150), { ...(on as object), auto_extract_enabled: false } as never)
    ).toBe(false);
    expect(shouldOfferExtraction(new File(['x'], 'a.mp3', { type: 'audio/mpeg' }), on)).toBe(false);
    expect(shouldOfferExtraction(video(150), null)).toBe(true);
  });

  it('has no speaker-range step: the speakers step only collects consent', () => {
    expect(defaultSteps().map((s) => s.id)).toEqual([
      'media',
      'tags',
      'collections',
      'model',
      'speakers',
      'review',
    ]);
  });

  it('shows the speakers step only when speakers apply and voiceprints are on', () => {
    const ids = (speakersApply: boolean, voiceprintsOn: boolean) =>
      visibleSteps(defaultSteps(), { speakersApply, voiceprintsOn }).map((s) => s.id);
    expect(ids(true, true)).toContain('speakers');
    expect(ids(true, false)).not.toContain('speakers');
    expect(ids(false, true)).not.toContain('speakers');
    expect(ids(true, true)).toHaveLength(defaultSteps().length);
  });

  it('does not offer extraction above the size the in-browser extractor accepts', () => {
    const capMb = DEFAULT_EXTRACTION_CONFIG.maxFileSize / (1024 * 1024);
    expect(shouldOfferExtraction(video(capMb), null)).toBe(true);
    expect(shouldOfferExtraction(video(capMb + 1), null)).toBe(false);
  });

  it('builds params with exactly the transcription keys and gates consent', () => {
    const base: TranscriptionChoices = {
      speakersApply: false,
      selectedWhisperModel: 'tiny',
      skipSummary: true,
      voiceprintConsent: true,
      voiceprintConsentNotice: NOTICE,
      voiceprintsOn: true,
    };
    const off = buildTranscriptionParams(base);
    expect(Object.keys(off).sort()).toEqual([
      'skipSummary',
      'voiceprintConsent',
      'voiceprintConsentNotice',
      'whisperModel',
    ]);
    expect(off).toEqual({
      whisperModel: 'tiny',
      skipSummary: true,
      voiceprintConsent: null,
      voiceprintConsentNotice: null,
    });
    const granted = buildTranscriptionParams({ ...base, speakersApply: true });
    expect(granted.voiceprintConsent).toBe('granted');
    // The notice the uploader saw travels with the statement, and only with it.
    expect(granted.voiceprintConsentNotice).toEqual(NOTICE);
    expect(
      buildTranscriptionParams({ ...base, speakersApply: true, voiceprintsOn: false })
        .voiceprintConsent
    ).toBeNull();
  });
});
