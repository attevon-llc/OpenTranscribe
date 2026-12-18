/**
 * Module doubles shared by the gallery toolbar tests.
 *
 * `vi.mock` factories are hoisted above every import, so a test pulls these in
 * through a dynamic import inside the factory:
 *
 *   vi.mock('$stores/app/locale', async () =>
 *     (await import('$testMocks/galleryToolbarMocks')).keyOnlyLocale()
 *   );
 *
 * The module is evaluated once per test file, so the gallery double below is a
 * per-file singleton: the copy the factory hands to the component is the same
 * one the test drives through `selectFiles` and inspects through
 * `galleryTriggers`.
 */
import { readable, writable } from 'svelte/store';
import { vi, type Mock } from 'vitest';
import english from '$lib/i18n/locales/en.json';

type Options = Record<string, unknown>;

/** `$stores/app/locale` whose translator answers with the key it was asked for. */
export function keyOnlyLocale() {
  return { t: readable((key: string) => key) };
}

/**
 * `$stores/app/locale` backed by the real English catalogue, resolved the way
 * i18next resolves it: a numeric `count` picks the `_one` / `_other` variant
 * when the catalogue has one, and every `{{name}}` placeholder takes the option
 * of that name. A key the catalogue lacks comes back as the key.
 */
export function englishLocale() {
  const catalogue = english as Record<string, string>;
  const translate = (key: string, options: Options = {}) => {
    const { count } = options;
    const pluralKey =
      typeof count === 'number' ? `${key}_${count === 1 ? 'one' : 'other'}` : undefined;
    const template = (pluralKey && catalogue[pluralKey]) ?? catalogue[key] ?? key;
    return Object.entries(options).reduce(
      (text, [name, value]) => text.replaceAll(`{{${name}}}`, String(value)),
      template
    );
  };
  return { t: readable(translate) };
}

const triggerNames = [
  'triggerTags',
  'triggerAddTags',
  'triggerRemoveTags',
  'triggerAddToCollection',
  'triggerCollections',
  'triggerExport',
  'triggerUpload',
  'triggerDeleteSelected',
  'triggerReprocess',
  'triggerSummarize',
  'triggerRedact',
  'triggerRetryFailed',
  'triggerSpeakerId',
  'triggerCancelProcessing',
  'notifyHiddenChanged',
  'triggerPlaceHold',
  'triggerQuarantine',
  'setSelecting',
  'selectAllFiles',
  'clearSelection',
] as const;

/** Every `galleryStore` member the toolbars call, each a spy. */
export const galleryTriggers = Object.fromEntries(
  triggerNames.map((name) => [name, vi.fn()])
) as Record<(typeof triggerNames)[number], Mock>;

const selectedCount = writable(0);
const galleryState = writable({ isSelecting: true, selectedFiles: new Set<string>() });

/**
 * `$stores/gallery/gallery` with spies for the triggers and writable selection stores.
 * The real store imports `$app/environment`, which vitest cannot resolve, and
 * the double lets a test set the selection directly.
 */
export function galleryStoreMock() {
  return {
    allFilesSelected: readable(false),
    galleryStore: galleryTriggers,
    selectedCount,
    galleryState,
  };
}

/** Puts exactly these file uuids in the gallery selection, in selecting mode. */
export function selectFiles(uuids: string[]) {
  selectedCount.set(uuids.length);
  galleryState.set({ selectedFiles: new Set(uuids), isSelecting: true });
}

/** Clears every spy and empties the selection: the per-test reset. */
export function resetGalleryDouble() {
  vi.clearAllMocks();
  selectFiles([]);
}
