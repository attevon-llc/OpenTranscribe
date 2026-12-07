/**
 * The closed sets the connection UI shows come from the server contract: a failure class, a
 * health error class or a task the server adds must arrive with a sentence in every locale,
 * not as a raw key. `backend/openapi.json` is the contract the generated types are cut from.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it, expect } from 'vitest';
import en from './locales/en.json';
import { HEALTH_ERROR_KEYS, TASK_KEYS, TEST_REASON_KEYS } from './llmConnectionKeys';

const english = en as Record<string, string>;
const contract = JSON.parse(
  readFileSync(resolve(__dirname, '../../../../backend/openapi.json'), 'utf-8')
) as { components: { schemas: Record<string, { enum?: string[] }> } };
const enumOf = (name: string) => contract.components.schemas[name]?.enum ?? [];

describe('closed-set copy', () => {
  it.each([
    ['LLMTestReason', TEST_REASON_KEYS],
    ['LLMErrorCode', HEALTH_ERROR_KEYS],
  ])('has exactly one sentence per member of %s', (name, map) => {
    expect(enumOf(name).length).toBeGreaterThan(0);
    expect(Object.keys(map).sort()).toEqual([...enumOf(name)].sort());
    for (const key of Object.values(map)) expect(english[key], key).toBeTruthy();
  });

  it('has a name and an explanation for every task the server offers', () => {
    expect(Object.keys(TASK_KEYS).sort()).toEqual([...enumOf('LLMTask')].sort());
    for (const { label, description } of Object.values(TASK_KEYS)) {
      expect(english[label], label).toBeTruthy();
      expect(english[description], description).toBeTruthy();
    }
  });
});
