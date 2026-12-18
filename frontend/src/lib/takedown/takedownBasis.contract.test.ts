/**
 * The takedown form's length limits are the server's: `TakedownNoticeCreate` in the OpenAPI
 * contract (`backend/app/schemas/takedown_notice.py`). A limit raised or lowered on one side only
 * would let the form accept text the API refuses, or refuse text the API accepts.
 */
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { BASIS_MAX_LENGTH, REFERENCE_MAX_LENGTH } from './takedownBasis';

const spec = JSON.parse(readFileSync(join(process.cwd(), '..', 'backend', 'openapi.json'), 'utf8'));
const notice = spec.components.schemas.TakedownNoticeCreate.properties as Record<
  string,
  { maxLength?: number; minLength?: number }
>;

describe('takedown notice limits match the API contract', () => {
  it('the basis text is capped where the server caps it', () => {
    expect(notice.basis?.maxLength).toBe(BASIS_MAX_LENGTH);
  });

  it("the requester's reference is capped where the server caps it", () => {
    expect(notice.requester_reference?.maxLength).toBe(REFERENCE_MAX_LENGTH);
  });

  it('both are required non-empty, as the form validates', () => {
    expect(notice.basis?.minLength).toBe(1);
    expect(notice.requester_reference?.minLength).toBe(1);
  });
});
