/**
 * Which source count the chat context bar shows (#1213).
 *
 * The server counts how many of a conversation's picked recordings the caller can still reach
 * (`scope_files_available`, the same rule as `scope_unavailable`). That count only describes
 * the picks it was computed for, so it applies while the bar shows the conversation's own
 * picks; a scope the user has just changed and not yet saved falls back to its pick count.
 */
import type { ChatScope, Conversation } from '$lib/types/chat';

function samePicks(a: string[] | undefined, b: string[] | undefined): boolean {
  const left = new Set(a ?? []);
  const right = new Set(b ?? []);
  return left.size === right.size && [...left].every((uuid) => right.has(uuid));
}

export function availableScopeFileCount(
  scope: ChatScope,
  conversation: Conversation | null | undefined
): number | null {
  const available = conversation?.scope_files_available;
  if (available === undefined || available === null || !conversation) return null;
  return samePicks(scope.file_uuids, conversation.scope.file_uuids) ? available : null;
}

/**
 * Whose scope a refused turn ran into, when the server has not said (a 409 mid-stream).
 *
 * A chat that pins no recording, collection or tag of its own inherits its project's scope, so
 * the dead scope is the project's; the detail's `scope_unavailable_reason` is authoritative
 * whenever it was read.
 */
export function deadScopeOwner(conversation: Conversation): 'conversation' | 'project' {
  const scope = conversation.scope;
  const pinsOwn =
    (scope?.file_uuids?.length ?? 0) +
      (scope?.collection_uuids?.length ?? 0) +
      (scope?.tag_names?.length ?? 0) >
    0;
  return conversation.project_uuid && !pinsOwn ? 'project' : 'conversation';
}
