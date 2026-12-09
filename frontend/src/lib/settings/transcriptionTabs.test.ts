import { describe, it, expect } from 'vitest';
import {
  resolveTranscriptionTab,
  transcriptionTabs,
  transcriptionVisible,
  type TranscriptionAccess,
} from './transcriptionTabs';

const access = (over: Partial<TranscriptionAccess> = {}): TranscriptionAccess => ({
  isAdmin: true,
  isSuperAdmin: true,
  prefsCap: true,
  asrCap: true,
  modelSelectionCap: true,
  vocabCap: true,
  ...over,
});

const ids = (a: TranscriptionAccess) => transcriptionTabs(a).map((tab) => tab.id);

describe('transcriptionTabs', () => {
  it('offers a super admin all seven tabs, unlocked, in the documented order', () => {
    expect(transcriptionTabs(access())).toEqual([
      { id: 'tx-language', locked: false },
      { id: 'tx-model', locked: false },
      { id: 'tx-library', locked: false },
      { id: 'tx-cloud', locked: false },
      { id: 'tx-policy', locked: false },
      { id: 'tx-vocabulary', locked: false },
      { id: 'tx-accuracy', locked: false },
    ]);
  });

  it('shows an admin the library and policy tabs locked', () => {
    const tabs = transcriptionTabs(access({ isSuperAdmin: false }));
    expect(tabs.filter((tab) => tab.locked).map((tab) => tab.id)).toEqual([
      'tx-library',
      'tx-policy',
    ]);
  });

  it('never offers a plain user the library or policy tabs', () => {
    expect(ids(access({ isAdmin: false, isSuperAdmin: false }))).toEqual([
      'tx-language',
      'tx-model',
      'tx-cloud',
      'tx-vocabulary',
      'tx-accuracy',
    ]);
  });

  it('drops the model tab only when neither ASR capability is on', () => {
    expect(ids(access({ asrCap: false, modelSelectionCap: false }))).toEqual([
      'tx-language',
      'tx-vocabulary',
      'tx-accuracy',
    ]);
  });

  it('keeps the model and library tabs when bring-your-own providers are off (#1207)', () => {
    expect(ids(access({ asrCap: false }))).toEqual([
      'tx-language',
      'tx-model',
      'tx-library',
      'tx-vocabulary',
      'tx-accuracy',
    ]);
  });

  it('drops the library without model selection and on a lite deployment', () => {
    expect(ids(access({ modelSelectionCap: false }))).not.toContain('tx-library');
    expect(ids(access({ modelSelectionCap: false }))).toContain('tx-model');
    expect(ids(access({ lite: true }))).not.toContain('tx-library');
  });

  it('drops language and accuracy without the prefs capability', () => {
    expect(ids(access({ prefsCap: false }))).toEqual([
      'tx-model',
      'tx-library',
      'tx-cloud',
      'tx-policy',
      'tx-vocabulary',
    ]);
  });

  it('drops the vocabulary tab without the vocabulary capability', () => {
    expect(ids(access({ vocabCap: false }))).not.toContain('tx-vocabulary');
  });

  it('hides the whole section when every capability is off', () => {
    const none = access({
      prefsCap: false,
      asrCap: false,
      modelSelectionCap: false,
      vocabCap: false,
    });
    expect(transcriptionVisible(none)).toBe(false);
    expect(transcriptionVisible(access())).toBe(true);
  });
});

describe('resolveTranscriptionTab', () => {
  const tabs = transcriptionTabs(access({ prefsCap: false }));

  it('honours a requested tab that is offered', () => {
    expect(resolveTranscriptionTab('tx-vocabulary', tabs)).toBe('tx-vocabulary');
  });

  it('falls back to the first tab when the requested one is absent', () => {
    expect(resolveTranscriptionTab('tx-language', tabs)).toBe('tx-model');
  });

  it('never lands an admin on a locked tab', () => {
    const adminTabs = transcriptionTabs(access({ isSuperAdmin: false }));
    expect(resolveTranscriptionTab('tx-policy', adminTabs)).toBe('tx-language');
  });

  it('returns null with no tabs', () => {
    expect(resolveTranscriptionTab('tx-language', [])).toBeNull();
  });
});
