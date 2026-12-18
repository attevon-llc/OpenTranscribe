/**
 * A checked read for tests: `defined(items[0])` is the element or a failure that names the
 * missing index, so `noUncheckedIndexedAccess` is satisfied without a `!` or a cast.
 */
export function defined<T>(value: T | null | undefined): T {
  if (value === null || value === undefined) {
    throw new Error('expected a value, got ' + String(value));
  }
  return value;
}
