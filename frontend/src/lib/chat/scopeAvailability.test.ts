import { describe, expect, it } from 'vitest';

import { availableScopeFileCount } from './scopeAvailability';
import { emptyScope, type ChatScope, type Conversation } from '$lib/types/chat';

function conversation(fileUuids: string[], available: number | undefined): Conversation {
  return {
    uuid: 'c1',
    title: null,
    is_archived: false,
    message_count: 1,
    scope: { ...emptyScope(), file_uuids: fileUuids },
    settings: {},
    llm_config_uuid: null,
    use_context: true,
    scope_files_available: available,
  } as Conversation;
}

const picks = (fileUuids: string[]): ChatScope => ({ ...emptyScope(), file_uuids: fileUuids });

describe('availableScopeFileCount (#1213)', () => {
  it("is the server's count when the shown scope is the conversation's", () => {
    expect(availableScopeFileCount(picks(['b', 'a']), conversation(['a', 'b'], 1))).toBe(1);
  });

  it('is null for picks the server has not counted yet', () => {
    expect(availableScopeFileCount(picks(['a', 'c']), conversation(['a', 'b'], 1))).toBeNull();
  });

  it('is null with no conversation, or one from a server that sends no count', () => {
    expect(availableScopeFileCount(picks(['a']), null)).toBeNull();
    expect(availableScopeFileCount(picks(['a']), conversation(['a'], undefined))).toBeNull();
  });
});
