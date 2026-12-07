/**
 * `GET /admin/engine-roles`: each engine role's health and the tasks waiting on it
 * (backend `api/endpoints/admin_engine_roles.py`). Admin only.
 */
import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';

export type EngineRoleStatus = components['schemas']['EngineRoleStatus'];
type EngineRolesResponse = components['schemas']['EngineRolesResponse'];

/** Every role, in the engine contract's order. A reply without `roles` is rejected here. */
export async function fetchEngineRoles(): Promise<EngineRoleStatus[]> {
  const { data } = await axiosInstance.get<EngineRolesResponse | undefined>('/admin/engine-roles');
  if (!Array.isArray(data?.roles)) throw new Error('engine roles reply has no roles');
  return data.roles;
}
