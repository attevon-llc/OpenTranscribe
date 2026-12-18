import { describe, it, expect } from 'vitest';
import {
  buildReprocessBody,
  languageChoices,
  buildStageGroups,
  countBulkResults,
  requiresSettingsStep,
  selectableStageIds,
  selectionHasDiarizationDisabled,
  selectionHasTranscript,
  toggleStage,
  wizardStepLabels,
} from './reprocessStages';
import { defined } from '$testMocks/defined';

const t = (key: string) => key;
const set = (...ids: string[]) => new Set(ids);

describe('selectionHasTranscript', () => {
  const done = { status: 'completed', transcript_segments: [{}] };
  it('needs a completed file with segments, single mode', () => {
    expect(selectionHasTranscript(done, false, [])).toBe(true);
    expect(selectionHasTranscript({ status: 'completed', total_segments: 3 }, false, [])).toBe(
      true
    );
    expect(selectionHasTranscript({ status: 'completed' }, false, [])).toBe(false);
    expect(selectionHasTranscript({ ...done, status: 'processing' }, false, [])).toBe(false);
    expect(selectionHasTranscript(null, false, [])).toBe(false);
  });
  it('in bulk mode any completed file will do, whatever the row schema carries', () => {
    expect(selectionHasTranscript(null, true, [{ status: 'error' }, { status: 'completed' }])).toBe(
      true
    );
    expect(selectionHasTranscript(done, true, [{ status: 'error' }])).toBe(false);
  });
});

describe('selectionHasDiarizationDisabled', () => {
  it('reads the file, or any file in bulk mode', () => {
    expect(selectionHasDiarizationDisabled({ diarization_disabled: true }, false, [])).toBe(true);
    expect(selectionHasDiarizationDisabled({}, false, [])).toBe(false);
    expect(selectionHasDiarizationDisabled(null, true, [{}, { diarization_disabled: true }])).toBe(
      true
    );
  });
});

describe('buildStageGroups', () => {
  const ids = (g: ReturnType<typeof buildStageGroups>) => g.map((x) => x.stages.map((s) => s.id));
  const disabled = (g: ReturnType<typeof buildStageGroups>) =>
    g.flatMap((x) => x.stages.map((s) => s.disabled));
  it('lists core, search and AI stages in the order the server pipeline runs them', () => {
    const groups = buildStageGroups(
      { hasTranscript: true, hasWordTimestamps: true, llmAvailable: true },
      t
    );
    expect(groups.map((g) => g.labelKey)).toEqual([
      'reprocess.coreProcessing',
      'reprocess.searchDiscovery',
      'reprocess.aiFeatures',
    ]);
    expect(ids(groups)).toEqual([
      ['transcription', 'rediarize'],
      ['search_indexing', 'analytics'],
      ['speaker_llm', 'summarization', 'topic_extraction'],
    ]);
    expect(disabled(groups)).toEqual([false, false, false, false, false, false, false]);
  });
  it('always allows full transcription, even with nothing to build on', () => {
    const groups = buildStageGroups(
      { hasTranscript: false, hasWordTimestamps: false, llmAvailable: true },
      t
    );
    expect(disabled(groups)).toEqual([false, true, true, true, true, true, true]);
  });
  it('gives the AI stages the transcript reason before the LLM reason', () => {
    const noLlm = buildStageGroups(
      { hasTranscript: true, hasWordTimestamps: true, llmAvailable: false },
      t
    );
    expect(defined(defined(noLlm[2]).stages[0]).disabledReason).toBe('reprocess.llmNotAvailable');
    const noText = buildStageGroups(
      { hasTranscript: false, hasWordTimestamps: false, llmAvailable: false },
      t
    );
    expect(defined(defined(noText[2]).stages[0]).disabledReason).toBe(
      'reprocess.transcriptRequired'
    );
  });
  it('keys re-diarize off word timestamps, not the transcript', () => {
    const groups = buildStageGroups(
      { hasTranscript: true, hasWordTimestamps: false, llmAvailable: false },
      t
    );
    expect(defined(defined(groups[0]).stages[1]).disabled).toBe(true);
    expect(defined(defined(groups[1]).stages[0]).disabled).toBe(false);
  });
});

describe('toggleStage', () => {
  it('adds and removes without touching the input set', () => {
    const start = set('analytics');
    const on = toggleStage(start, 'search_indexing');
    expect([...on]).toEqual(['analytics', 'search_indexing']);
    expect([...start]).toEqual(['analytics']);
    expect([...toggleStage(on, 'analytics')]).toEqual(['search_indexing']);
  });
  it('makes transcription and re-diarize exclusive in both directions', () => {
    expect([...toggleStage(set('rediarize', 'analytics'), 'transcription')]).toEqual([
      'analytics',
      'transcription',
    ]);
    expect([...toggleStage(set('transcription'), 'rediarize')]).toEqual(['rediarize']);
  });
  it('does not drop the other one when turning a stage OFF', () => {
    expect([...toggleStage(set('transcription', 'analytics'), 'analytics')]).toEqual([
      'transcription',
    ]);
  });
});

describe('selectableStageIds', () => {
  it('skips disabled stages and re-diarize', () => {
    const stages = [
      { id: 'transcription', disabled: false },
      { id: 'rediarize', disabled: false },
      { id: 'analytics', disabled: true },
      { id: 'summarization', disabled: false },
    ].map((s) => ({ ...s, labelKey: '', descKey: '', disabledReason: '' }));
    expect(selectableStageIds(stages)).toEqual(['transcription', 'summarization']);
  });
});

describe('wizard steps', () => {
  it('adds a settings step for transcription and re-diarize (model, track, language)', () => {
    expect(requiresSettingsStep(set('transcription'))).toBe(true);
    expect(requiresSettingsStep(set('rediarize'))).toBe(true);
    expect(requiresSettingsStep(set('analytics'))).toBe(false);
    expect(wizardStepLabels(true)).toHaveLength(3);
    expect(wizardStepLabels(false)).toEqual(['reprocess.stepStages', 'reprocess.stepReview']);
  });
});

describe('buildReprocessBody', () => {
  const base = { model: null, modelChoiceEnabled: true };
  it('sends only the stages when there is no model', () => {
    expect(buildReprocessBody({ ...base, stages: ['rediarize'] })).toEqual({
      stages: ['rediarize'],
    });
  });
  it('carries no speaker-count key whatever the stages', () => {
    for (const stages of [['rediarize'], ['transcription'], ['transcription', 'summarization']]) {
      const body = buildReprocessBody({ ...base, stages, model: 'base' });
      expect(Object.keys(body).filter((k) => /speakers/i.test(k))).toEqual([]);
      expect(body).toHaveProperty('stages', stages);
    }
  });
  it('sends the model only when one was chosen AND the deployment lets users choose', () => {
    const body = (o: object) => buildReprocessBody({ ...base, stages: ['transcription'], ...o });
    expect(body({ model: 'base' })).toHaveProperty('whisper_model', 'base');
    expect(body({ model: 'base', modelChoiceEnabled: false })).not.toHaveProperty('whisper_model');
    expect(body({ model: null })).not.toHaveProperty('whisper_model');
  });
});

describe('countBulkResults', () => {
  it('counts started and not started', () => {
    expect(countBulkResults([{ success: true }, { success: false }, { success: true }])).toEqual({
      successful: 2,
      failed: 1,
    });
    expect(countBulkResults([])).toEqual({ successful: 0, failed: 0 });
  });
});

describe('forced language (#1263)', () => {
  const base = {
    model: null,
    modelChoiceEnabled: true,
  };
  it('is sent with the transcription stage only', () => {
    expect(buildReprocessBody({ ...base, stages: ['transcription'], language: 'fr' })).toEqual({
      stages: ['transcription'],
      language: 'fr',
    });
    // The server answers 422 for a language on a run that does not transcribe.
    expect(buildReprocessBody({ ...base, stages: ['rediarize'], language: 'fr' })).toEqual({
      stages: ['rediarize'],
    });
  });
  it('is omitted when unset', () => {
    expect(buildReprocessBody({ ...base, stages: ['transcription'], language: null })).toEqual({
      stages: ['transcription'],
    });
  });
  it('lists auto-detect first and the rest by name', () => {
    expect(languageChoices({ fr: 'French', auto: 'Auto-detect', de: 'German' })).toEqual([
      ['auto', 'Auto-detect'],
      ['fr', 'French'],
      ['de', 'German'],
    ]);
    expect(languageChoices(null)).toEqual([]);
  });
});
