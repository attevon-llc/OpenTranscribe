/**
 * Stubs shared by the legal-hold suites (`PlaceHoldDialog`, `LegalHoldsPanel`): the collection list
 * and the admin file search the "Place legal hold" dialog reads. `vi.mock` stays in each test file:
 * `const mocks = await vi.hoisted(() => import('$testMocks/legalHoldMocks'));` then
 * `vi.mock('$lib/api/collections', () => mocks.collectionsModule())`. Imports no app module.
 */
import { vi } from 'vitest';

export const collectionsApi = { list: vi.fn() };

/** `$lib/api/collections` handing out `collectionsApi`. */
export const collectionsModule = () => ({ CollectionsApi: collectionsApi });

/** `$lib/api/fileSearch` as the dialog reads it. */
export const fileSearch = { searchAdminFiles: vi.fn() };
