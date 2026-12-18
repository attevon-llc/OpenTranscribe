/**
 * Module factories shared by the `LLMSettings.*` suites. `vi.mock` stays in each test file:
 * `const mocks = await vi.hoisted(() => import('$testMocks/llmSettingsMocks'));` then
 * `vi.mock('$lib/api/llmSettings', () => mocks.llmSettingsModule(api))`. Imports no app module.
 */
import { vi } from 'vitest';

/** The real `$lib/api/llmSettings` with the listed `LLMSettingsApi` calls swapped for `api`. */
export const llmSettingsModule = async (api: Record<string, unknown>) => {
  const actual =
    await vi.importActual<typeof import('$lib/api/llmSettings')>('$lib/api/llmSettings');
  return { ...actual, LLMSettingsApi: { ...actual.LLMSettingsApi, ...api } };
};

/** `$lib/axios` answering the panel's auto-summary preference read and write with "enabled". */
export const aiSummaryAxiosModule = () => ({
  default: {
    get: vi.fn().mockResolvedValue({ data: { ai_summary_enabled: true } }),
    put: vi.fn().mockResolvedValue({ data: { ai_summary_enabled: true } }),
  },
});

/** `$lib/services/llmService` reporting an available model. */
export const availableLlmServiceModule = () => ({
  llmService: { getStatus: vi.fn().mockResolvedValue({ available: true }) },
});

/** `$lib/api/llmTaskAssignments` with no per-task assignment. */
export const noTaskAssignmentsModule = () => ({
  LLMTaskAssignmentsApi: { list: vi.fn().mockResolvedValue({ assignments: [] }), assign: vi.fn() },
});
