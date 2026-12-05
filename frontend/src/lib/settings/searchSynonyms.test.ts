import { describe, it, expect } from 'vitest';
import { parseRuleLines, synonymsRefusal } from './searchSynonyms';

const refusal = (detail: unknown) => ({ response: { status: 422, data: { detail } } });

describe('parseRuleLines', () => {
  it('trims lines and drops blank ones, keeping order', () => {
    expect(parseRuleLines('  car, auto \n\n\t\ntv => television  \n')).toEqual([
      'car, auto',
      'tv => television',
    ]);
  });

  it('is empty for an empty box', () => {
    expect(parseRuleLines('')).toEqual([]);
  });
});

describe('synonymsRefusal', () => {
  it('maps a rule error to its i18n key and the rule number', () => {
    expect(synonymsRefusal(refusal({ code: 'search.synonyms.rule_needs_terms', line: 3 }))).toEqual(
      {
        key: 'settings.search.synonymsError.ruleNeedsTerms',
        line: 3,
      }
    );
  });

  it('maps a whole-set error, which has no line', () => {
    expect(synonymsRefusal(refusal({ code: 'search.synonyms.needs_rebuild' }))).toEqual({
      key: 'settings.search.synonymsError.needsRebuild',
      line: undefined,
    });
  });

  it('ignores an unknown code and any other error shape', () => {
    expect(synonymsRefusal(refusal({ code: 'something.else' }))).toBeUndefined();
    expect(synonymsRefusal(new Error('network'))).toBeUndefined();
    expect(synonymsRefusal(refusal('plain string'))).toBeUndefined();
  });
});
