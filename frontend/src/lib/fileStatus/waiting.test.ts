import { describe, expect, it } from 'vitest';
import { engineRoleLabel, waitingText } from './waiting';

const STRINGS: Record<string, string> = {
  'engineRoles.role.text_embed': 'Such-Embeddings',
  'engineRoles.reason.not_ready': 'die Engine hat es noch nicht geladen',
};

function t(key: string, options?: Record<string, unknown>): string {
  if (key === 'engineRoles.waitingFor') return `Wartet auf ${options?.role}: ${options?.reason}`;
  return STRINGS[key] ?? key;
}

describe('waitingText', () => {
  it('builds the sentence in the interface language from the two codes', () => {
    expect(
      waitingText(t, {
        waiting_for: 'text.embed',
        waiting_reason: 'not_ready',
        waiting_display: 'Waiting for search embeddings: the engine has not loaded it yet',
      })
    ).toBe('Wartet auf Such-Embeddings: die Engine hat es noch nicht geladen');
  });

  it("falls back to the server's sentence for a code this build does not know", () => {
    expect(
      waitingText(t, {
        waiting_for: 'live.stream',
        waiting_reason: 'not_ready',
        waiting_display: 'Waiting for live: the engine has not loaded it yet',
      })
    ).toBe('Waiting for live: the engine has not loaded it yet');
  });

  it('is null for a task that is not waiting', () => {
    expect(waitingText(t, {})).toBeNull();
    expect(waitingText(t, { waiting_for: 'text.embed', waiting_reason: null })).toBeNull();
  });
});

describe('engineRoleLabel', () => {
  it('translates a known role and keeps the server label otherwise', () => {
    expect(engineRoleLabel(t, 'text.embed', 'search embeddings')).toBe('Such-Embeddings');
    expect(engineRoleLabel(t, 'live.stream', 'live')).toBe('live');
  });
});
