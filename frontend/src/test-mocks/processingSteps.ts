/** A `ProcessingStep` with every field defaulted, for the ProcessingProvenance suites. */
import type { ProcessingStep } from '$lib/types/media';

export function step(
  overrides: Partial<ProcessingStep> & Pick<ProcessingStep, 'step'>
): ProcessingStep {
  return {
    status: 'done',
    recorded: 'full',
    provider: null,
    provider_display: null,
    model: null,
    where: null,
    timing: null,
    ...overrides,
  };
}
