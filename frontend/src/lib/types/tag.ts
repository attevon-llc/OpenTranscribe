/*
 * Hand-written mirror of `backend/app/schemas/tag.py` (tags have no generated client types).
 * Field names stay snake_case: they are the wire format.
 */

type TagOwnership = 'mine' | 'system' | 'shared_with_me';

export interface Tag {
  uuid: string;
  name: string;
  source?: string | null;
  /** Who the tag belongs to; absent on payloads that predate the field (treated as `mine`). */
  ownership?: TagOwnership;
  /** The server's verdict on whether the caller may rename or delete this tag. */
  can_write: boolean;
}

export interface TagWithCount extends Tag {
  usage_count: number;
}

/**
 * Shared-vocabulary (system) tags are writable by a super administrator, and by an
 * administrator only on a single-tenant install. An unknown tenancy counts as multi-tenant.
 */
export function canWriteSystemTags(
  role: string | undefined,
  tenancyMode: 'single' | 'multi' | undefined
): boolean {
  if (role === 'super_admin') return true;
  return role === 'admin' && tenancyMode === 'single';
}

/** The tag manager's ownership filter: every ownership value, or all of them. */
export type TagScope = 'all' | TagOwnership;

/** A tag on a file selection, with how many of the selected files carry it. */
export interface TagOnSelection extends Tag {
  file_count: number;
  selection_size: number;
}

export interface TagShareTarget {
  uuid: string;
  target_type: 'user' | 'group';
  display_name: string;
  shared_by?: string | null;
}

export interface TagShareCreate {
  target_user_uuid?: string;
  target_group_uuid?: string;
}

export interface TaggedFile {
  uuid: string;
  display_title: string;
  status?: string | null;
  formatted_duration?: string | null;
}

export interface TagFileList {
  files: TaggedFile[];
  total: number;
}

export interface TagListFilters {
  unused?: boolean;
  colliding?: boolean;
  scope?: TagScope;
}

interface TagClusterMember extends Tag {
  usage_count: number;
  suggested_survivor: boolean;
}

interface TagClusterSuggestion extends Tag {
  usage_count: number;
  similarity: number;
}

/** Tags whose names normalize to the same key, plus near misses worth folding in. */
export interface TagCollisionCluster {
  normalized_name: string;
  members: TagClusterMember[];
  suggested_survivor_uuid: string | null;
  suggestions: TagClusterSuggestion[];
}

interface TagImpactEntry {
  uuid: string;
  name: string;
  accessible_file_count: number;
  total_file_count: number;
}

/** What a delete or merge would touch: files the caller can see, and files in total. */
export interface TagImpact {
  tags: TagImpactEntry[];
  accessible_file_count: number;
  total_file_count: number;
}

export interface TagRenameRequest {
  name: string;
  confirm_merge?: boolean;
}

export interface TagMergeRequest {
  source_uuids: string[];
}

export interface TagMutationResult {
  tag: Tag | null;
  merged: boolean;
  requires_confirmation: boolean;
  deleted_uuids: string[];
  impact: TagImpact;
}

export type BulkTagAction = 'add_tag' | 'remove_tag';

export type BulkTagOutcome = 'added' | 'already_present' | 'removed' | 'not_present' | 'failed';

export interface BulkTagActionResult {
  file_uuid: string;
  success: boolean;
  message: string;
  error: string | null;
  outcome: BulkTagOutcome | null;
}
