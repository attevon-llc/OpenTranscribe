/**
 * Client for the settings registry routes (`/admin/settings/registry`): every setting that moved
 * from `.env` to the admin tier, with the source of its effective value. Types come from the
 * generated contract.
 */

import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';

export type RegistrySetting = components['schemas']['RegistrySetting'];
export type RegistrySettingsResponse = components['schemas']['RegistrySettingsResponse'];

const BASE = '/admin/settings/registry';

export async function listRegistrySettings(): Promise<RegistrySetting[]> {
  const response = await axiosInstance.get<RegistrySettingsResponse>(BASE);
  return response.data.items;
}
