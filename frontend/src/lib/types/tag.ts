import type { components, paths } from '$lib/api/generated/openapi';

/*
 * Tag wire types, generated from `backend/openapi.json` (`npm run generate:api-types`). The
 * names are the ones the components already import; field names stay snake_case, the wire
 * format. Only the request-side shapes the schema cannot express are written out below.
 */

type Schemas = components['schemas'];

export type Tag = Schemas['Tag'];
export type TagWithCount = Schemas['TagWithCount'];
export type TagOnSelection = Schemas['TagOnSelection'];
export type TagShareTarget = Schemas['TagShareTarget'];
export type TagShareCreate = Schemas['TagShareCreate'];
export type TaggedFile = Schemas['TaggedFile'];
export type TagFileList = Schemas['TagFileList'];
export type TagCollisionCluster = Schemas['TagCollisionCluster'];
export type TagImpact = Schemas['TagImpact'];
export type TagMutationResult = Schemas['TagMutationResult'];
export type BulkTagOutcome = Schemas['BulkTagOutcome'];
export type BulkTagActionResult = Schemas['BulkActionResult'];

/** The rename body; the server defaults `confirm_merge` to false, so a caller may leave it out. */
export type TagRenameRequest = Omit<Schemas['TagRenameRequest'], 'confirm_merge'> &
  Partial<Pick<Schemas['TagRenameRequest'], 'confirm_merge'>>;

/** The tag manager's ownership filter: every ownership value, or all of them. */
export type TagScope = NonNullable<TagListQuery['scope']>;

/** The `GET /tags` query: what narrows the library listing. */
type TagListQuery = NonNullable<paths['/api/tags']['get']['parameters']['query']>;
export type TagListFilters = Pick<TagListQuery, 'unused' | 'colliding' | 'scope'>;

export type BulkTagAction = 'add_tag' | 'remove_tag';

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
