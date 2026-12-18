/**
 * Client for the settings registry routes (`/admin/settings/registry`): every setting that moved
 * from `.env` to the admin tier, with the source of its effective value. Types come from the
 * generated contract.
 */

import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';

export type RegistrySetting = components['schemas']['RegistrySetting'];
type RegistrySettingsResponse = components['schemas']['RegistrySettingsResponse'];

const BASE = '/admin/settings/registry';

export async function listRegistrySettings(): Promise<RegistrySetting[]> {
  const response = await axiosInstance.get<RegistrySettingsResponse>(BASE);
  return response.data.items;
}

/** Store an admin's value for a `system_settings` registry setting; it wins over `.env` from then on. */
export async function updateRegistrySetting(
  envName: string,
  value: boolean | number | string
): Promise<RegistrySetting> {
  const response = await axiosInstance.put<RegistrySetting>(
    `${BASE}/${encodeURIComponent(envName)}`,
    { value }
  );
  return response.data;
}

/** Remove the stored value, so `.env` or the coded default applies again. */
export async function removeRegistrySetting(envName: string): Promise<RegistrySetting> {
  const response = await axiosInstance.delete<RegistrySetting>(
    `${BASE}/${encodeURIComponent(envName)}`
  );
  return response.data;
}
