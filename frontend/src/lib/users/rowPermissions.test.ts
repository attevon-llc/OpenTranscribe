import { describe, it, expect } from 'vitest';
import { canAssignElevatedRoles, isSuperAdmin, type Viewer } from './rowPermissions';

const admin: Viewer = { uuid: 'me', role: 'admin' };
const superAdmin: Viewer = { uuid: 'me', role: 'super_admin' };

describe('isSuperAdmin / canAssignElevatedRoles', () => {
  it.each([
    [superAdmin, true],
    [admin, false],
    [{ uuid: 'me', role: 'user' }, false],
    [null, false],
    [undefined, false],
  ])('%o -> %s', (viewer, expected) => {
    expect(isSuperAdmin(viewer)).toBe(expected);
    expect(canAssignElevatedRoles(viewer)).toBe(expected);
  });
});
