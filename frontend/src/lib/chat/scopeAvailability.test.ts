import { describe, expect, it } from 'vitest';

import { availableScopeFileCount, deadScopeOwner } from './scopeAvailability';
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

describe('deadScopeOwner', () => {
  it('is the project when the chat pins nothing of its own and has a project', () => {
    expect(deadScopeOwner({ ...conversation([], 0), project_uuid: 'p1' })).toBe('project');
  });

  it('is the conversation when it pins its own recordings or has no project', () => {
    expect(deadScopeOwner({ ...conversation(['a'], 0), project_uuid: 'p1' })).toBe('conversation');
    expect(deadScopeOwner(conversation([], 0))).toBe('conversation');
  });

  it('counts collections and tags as the chat pinning something of its own', () => {
    const withTag = conversation([], 0);
    withTag.scope = { ...withTag.scope, tag_names: ['atlas'] };
    expect(deadScopeOwner({ ...withTag, project_uuid: 'p1' })).toBe('conversation');
  });
});
