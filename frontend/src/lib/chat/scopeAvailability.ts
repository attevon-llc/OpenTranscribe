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
