/**
 * WCAG 2.5.3 Label in Name, the way axe-core's `label-content-name-mismatch` rule checks it
 * (the rule the e2e a11y gate runs): a control that shows text and also carries an
 * `aria-label` / `aria-labelledby` must have that text, as whole words in order, inside its
 * accessible name. axe drops anything in parentheses from both sides first, so a count or step
 * number that only appears as "(1 unread)" does not count. Single non-digit characters ("?",
 * "x") and text without a letter or digit are not checked.
 */

const WORD = new Intl.Segmenter(undefined, { granularity: 'word' });

/** The words of `text`: parentheses and their content removed, punctuation dropped. */
export function wordsOf(text: string): string[] {
  let current = text;
  for (let next = current.replace(/\([^()]*\)/g, ''); next !== current; ) {
    current = next;
    next = current.replace(/\([^()]*\)/g, '');
  }
  const flat = current.normalize('NFKD').toLowerCase();
  return [...WORD.segment(flat)].filter((s) => s.isWordLike).map((s) => s.segment);
}

const checked = (text: string): boolean => {
  const trimmed = text.trim();
  if (trimmed.length === 0) return false;
  if (trimmed.length === 1 && /\D/.test(trimmed)) return false;
  return /[\p{L}\p{N}]/u.test(trimmed);
};

/** True when `visible` sits inside `name` as a run of whole words (or is not checkable). */
export function labelInName(visible: string, name: string): boolean {
  if (!checked(visible) || !checked(name)) return true;
  const want = wordsOf(visible);
  const have = wordsOf(name);
  if (want.length === 0) return true;
  for (let i = 0; i + want.length <= have.length; i++) {
    if (want.every((w, j) => have[i + j] === w)) return true;
  }
  return false;
}

const CONTROLS = [
  'button',
  'a[href]',
  'summary',
  '[role="button"]',
  '[role="tab"]',
  '[role="link"]',
  '[role="menuitem"]',
  '[role="switch"]',
  '[role="checkbox"]',
  '[role="radio"]',
].join(',');

/** Every named control under `root` whose visible text is missing from its accessible name. */
export function labelInNameMismatches(root: ParentNode): string[] {
  const found: string[] = [];
  for (const el of root.querySelectorAll<HTMLElement>(CONTROLS)) {
    const name = el.getAttribute('aria-label') ?? '';
    const visible = (el.textContent ?? '').replace(/\s+/g, ' ').trim();
    if (name !== '' && !labelInName(visible, name)) found.push(`"${visible}" is not in "${name}"`);
  }
  return found;
}
