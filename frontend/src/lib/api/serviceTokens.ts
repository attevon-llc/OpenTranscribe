/**
 * API client for service accounts and their scoped tokens
 * (`/api/admin/service-accounts`, super_admin, issue #1393).
 *
 * Wire types are aliases of the generated contract. The plaintext token is returned
 * once, by `createToken` and `rotateToken`, and never again.
 */
import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';

type Schemas = components['schemas'];

export type ServiceAccount = Schemas['ServiceAccountResponse'];
export type ServiceAccountPage = Schemas['ServiceAccountPage'];
export type ServiceToken = Schemas['ServiceTokenResponse'];
export type ServiceTokenPage = Schemas['ServiceTokenPage'];
export type ServiceTokenCreated = Schemas['ServiceTokenCreatedResponse'];
export type ServiceTokenScope = Schemas['ServiceTokenCreate']['scopes'][number];
export type ServiceTokenStatus = ServiceToken['display_status'];

/** Request shapes with the server-defaulted fields optional. */
export type ServiceTokenCreateRequest = Pick<Schemas['ServiceTokenCreate'], 'name' | 'scopes'> &
  Partial<Omit<Schemas['ServiceTokenCreate'], 'name' | 'scopes'>>;
export type ServiceTokenRotateRequest = Partial<Schemas['ServiceTokenRotate']>;

const BASE = '/admin/service-accounts';

export class ServiceAccountsApi {
  static async list(cursor?: string | null): Promise<ServiceAccountPage> {
    const response = await axiosInstance.get(BASE, { params: cursor ? { cursor } : undefined });
    return response.data;
  }

  static async create(name: string): Promise<ServiceAccount> {
    const response = await axiosInstance.post(BASE, { name });
    return response.data;
  }

  static async listTokens(accountUuid: string, cursor?: string | null): Promise<ServiceTokenPage> {
    const response = await axiosInstance.get(`${BASE}/${accountUuid}/tokens`, {
      params: cursor ? { cursor } : undefined,
    });
    return response.data;
  }

  static async createToken(
    accountUuid: string,
    payload: ServiceTokenCreateRequest
  ): Promise<ServiceTokenCreated> {
    const response = await axiosInstance.post(`${BASE}/${accountUuid}/tokens`, payload);
    return response.data;
  }

  static async rotateToken(
    accountUuid: string,
    tokenUuid: string,
    payload: ServiceTokenRotateRequest = {}
  ): Promise<ServiceTokenCreated> {
    const response = await axiosInstance.post(
      `${BASE}/${accountUuid}/tokens/${tokenUuid}/rotate`,
      payload
    );
    return response.data;
  }

  static async revokeToken(accountUuid: string, tokenUuid: string): Promise<ServiceToken> {
    const response = await axiosInstance.delete(`${BASE}/${accountUuid}/tokens/${tokenUuid}`);
    return response.data;
  }
}
