import { describe, it, expect } from 'vitest';
import type { UserLLMSettings } from '$lib/api/llmSettings';
import { deleteMessage, healthView, needsAttention } from './llmConnectionView';

const cfg = (o: Partial<UserLLMSettings>) => ({ name: 'Conn', tasks: [], ...o }) as UserLLMSettings;
const t = (key: string, options?: Record<string, unknown>) =>
  options ? `${key}|${JSON.stringify(options)}` : key;

describe('healthView', () => {
  it('puts the newest real call ahead of what a test once said', () => {
    expect(
      healthView(
        cfg({
          test_status: 'success',
          health: { state: 'error', last_error_code: 'auth_failed', last_error_at: '2026-01-02' },
        })
      )
    ).toEqual({ kind: 'error', code: 'auth_failed', at: '2026-01-02' });
    expect(
      healthView(
        cfg({
          test_status: 'failed',
          health: { state: 'healthy', last_used_at: '2026-01-03' },
        })
      )
    ).toEqual({ kind: 'healthy', at: '2026-01-03' });
  });
  it('falls back to the explicit test while no feature has used the connection', () => {
    const neverUsed = { state: 'never_used' as const };
    expect(
      healthView(cfg({ health: neverUsed, test_status: 'success', last_tested: 'T' }))
    ).toEqual({
      kind: 'testedOk',
      at: 'T',
    });
    expect(healthView(cfg({ health: neverUsed, test_status: 'failed', last_tested: 'T' }))).toEqual(
      {
        kind: 'testFailed',
        at: 'T',
      }
    );
  });
  it('says not tested for an untested, pending or unreported connection', () => {
    for (const test_status of ['untested', 'pending', undefined] as const) {
      expect(healthView(cfg({ test_status }))).toEqual({ kind: 'notTested' });
    }
  });
  it('flags what needs a look and nothing that is fine', () => {
    expect(needsAttention({ kind: 'notTested' })).toBe(true);
    expect(needsAttention({ kind: 'testFailed', at: null })).toBe(true);
    expect(needsAttention({ kind: 'error', code: null, at: null })).toBe(true);
    expect(needsAttention({ kind: 'healthy', at: null })).toBe(false);
    expect(needsAttention({ kind: 'testedOk', at: null })).toBe(false);
  });
});

describe('deleteMessage', () => {
  const opts = { isDefault: false, defaultName: 'Home vLLM', locale: 'en' };
  it('names the tasks that will move to the default', () => {
    const text = deleteMessage(cfg({ tasks: ['chat', 'summary'] }), opts, t);
    expect(text).toContain('llm.connections.delete.message');
    expect(text).toContain(
      'llm.connections.delete.fallback|{"tasks":"llm.connections.task.chat.label and llm.connections.task.summary.label","name":"Home vLLM"}'
    );
  });
  it('says nothing about tasks when none use the connection', () => {
    expect(deleteMessage(cfg({}), opts, t)).toBe('llm.connections.delete.message|{"name":"Conn"}');
  });
  it('warns that its tasks stop working when no default would remain', () => {
    const text = deleteMessage(cfg({ tasks: ['topics'] }), { ...opts, defaultName: null }, t);
    expect(text).toContain('llm.connections.delete.fallbackNone');
    expect(text).not.toContain('llm.connections.delete.fallback|');
  });
  it('explains what happens to the default itself', () => {
    const text = deleteMessage(cfg({ tasks: ['chat'] }), { ...opts, isDefault: true }, t);
    expect(text).toContain('llm.connections.delete.fallbackNone');
    expect(text).toContain('llm.connections.delete.defaultNote');
  });
});
