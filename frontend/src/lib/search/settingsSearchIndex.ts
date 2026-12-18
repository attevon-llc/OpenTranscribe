/**
 * settingsSearchIndex — build a searchable index of settings from the i18n tree.
 *
 * The settings panels are 100% translated via flat dot-notation i18n keys, so the
 * localized text is the natural search corpus: sourcing from the key tree means
 * search works in all 12 locales for free and automatically covers enumerated
 * option labels built with template-literal keys (which a component grep misses).
 *
 * This module is pure/testable. The caller supplies:
 *   - `dict`: the flat locale dictionary (i18next.getResourceBundle(lng,'translation'))
 *   - `visibleSections`: the sections the current user can actually open (already
 *     capability/edition-filtered by SettingsModal) with their resolved labels.
 * so the index never surfaces a section the user can't navigate to.
 */
import type { SettingsSection } from '$stores/settings/settingsModalStore';
import { createFuzzyIndex, type FuzzyIndex } from './fuzzyMatcher';

export interface SettingsSearchItem {
  /** Section to navigate to when this result is chosen. */
  sectionId: SettingsSection;
  /** Parent section name (shown under the result, macOS style). */
  sectionLabel: string;
  /** The matched setting's display text. */
  label: string;
  /** Searchable text (label + any paired help/description). */
  keywords: string;
  /** Text used to locate + flash the control in the DOM after navigation. */
  anchorText: string;
  /** True for the row that represents the section itself. */
  isSectionTitle: boolean;
}

/**
 * i18n namespaces (full key prefixes) whose leaves belong to each section. Sub-panel
 * namespaces are folded into their parent section so their settings are findable and
 * navigation lands somewhere the user can actually reach. Seeded from SettingsModal's
 * `sidebarSections`; keep in sync when sections/panels are added.
 *
 * `asr-provider`, `custom-vocabulary`, `engine-settings` and `speaker-attributes` are tabs of
 * the Transcription / Speaker Identification rows, not sidebar rows; SettingsModal adds them to
 * the searchable set as aliases, so a hit lands on the right tab. Speaker detection, speaker
 * count and the pyannote.ai key live under `settings.speakerIdentification` and resolve to the
 * `speaker-identification` row (its first tab).
 */
const SECTION_NAMESPACES: Partial<Record<SettingsSection, string[]>> = {
  'system-statistics': ['settings.statistics'],
  'file-status': ['settings.fileStatus'],
  legal: ['settings.legal'],
  'privacy-data': ['privacyData'],
  'org-privacy-rights': ['privacyData.consent', 'privacyData.requests'],
  billing: ['billing'],
  usage: ['usage'],
  team: ['team'],
  'audit-logs': ['settings.auditLog'],
  authentication: [
    'settings.authentication',
    'settings.ldap',
    'settings.oidc',
    'settings.pki',
    'settings.localAuth',
    'settings.session',
  ],
  'admin-users': ['settings.users', 'settings.accountStatus'],
  'data-integrity': ['settings.dataIntegrity'],
  retention: ['settings.retention', 'settings.cache'],
  backup: ['settings.backup'],
  'search-indexing': ['settings.searchIndexing', 'settings.search'],
  'embedding-migration': ['voiceprintUpgrade'],
  'admin-task-health': ['settings.taskHealth', 'settings.retry'],
  groups: ['groups'],
  profile: ['settings.profile', 'settings.security', 'settings.certificate', 'settings.language'],
  'ai-prompts': ['settings.aiPrompts', 'prompts'],
  'asr-provider': ['settings.asrProvider', 'settings.asrEngine'],
  'local-models': ['settings.localModels'],
  'asr-provider-policy': ['settings.asrPolicy'],
  'engine-settings': ['settings.engineSettings'],
  'speaker-identification': ['settings.speakerIdentification'],
  'redaction-policy': ['settings.redactionPolicy'],
  'auto-labeling': ['autoLabel'],
  'custom-vocabulary': ['settings.customVocabulary', 'settings.vocabulary'],
  'content-redaction': ['settings.contentRedaction'],
  chat: ['chat.settings', 'chat.controls'],
  'chat-admin': ['chat.adminSettings', 'chat.settings.tabs.advanced'],
  'llm-provider': ['settings.llmProvider', 'llm'],
  'llm-usage': ['settings.llmUsage'],
  'organization-context': ['settings.orgContext'],
  'speaker-attributes': ['settings.speakerAttributes'],
  'processing-pipeline': ['settings.pipeline'],
  transcription: ['settings.transcription'],
  'audio-extraction': ['settings.audioExtraction'],
  'media-sources': ['settings.mediaSources'],
  'watch-sources': ['settings.watchSources'],
  'watch-sources-email': ['settings.emailNotifications'],
  recording: ['settings.recording'],
  download: ['settings.download'],
};

/**
 * Leaf tokens that are UI chrome (buttons/toasts/status), not real settings. The
 * last dotted segment of a key is checked against this set. Descriptions/help/hints
 * are intentionally NOT excluded — they are wanted in the index.
 */
const STOP_LEAVES = new Set(
  [
    'save',
    'saving',
    'saved',
    'saveFailed',
    'saveError',
    'saveSuccess',
    'saveChanges',
    'cancel',
    'close',
    'confirm',
    'confirming',
    'delete',
    'deleting',
    'deleted',
    'remove',
    'removing',
    'removed',
    'edit',
    'editing',
    'add',
    'adding',
    'added',
    'back',
    'retry',
    'retrying',
    'refresh',
    'refreshing',
    'reset',
    'resetting',
    'apply',
    'applying',
    'loading',
    'loadFailed',
    'loadError',
    'updating',
    'updated',
    'success',
    'error',
    'errorTitle',
    'testing',
    'testConnection',
    'testSuccess',
    'testFailed',
    'dismiss',
    'discard',
    'saveButton',
    'cancelButton',
  ].map((s) => s.toLowerCase())
);

/**
 * Keys a section's namespace would otherwise claim but another section owns. The chat
 * Advanced tab's own strings sit under `chat.settings`, which belongs to the General tab.
 */
const EXCLUDED_KEY_PREFIXES: Partial<Record<SettingsSection, string[]>> = {
  chat: ['chat.settings.tabs.advanced'],
};

/** Secondary text suffixes: these leaves are folded into their base setting as keywords. */
const SECONDARY_SUFFIX = /(Help|Hint|Description|Desc|Note|Tooltip|Subtitle|Caption|Placeholder)$/;

function cleanText(value: string): string {
  return value
    .replace(/\{\{[^}]*\}\}/g, '') // strip i18n interpolation placeholders
    .replace(/<[^>]*>/g, ' ') // strip any stray html
    .replace(/\s+/g, ' ')
    .trim();
}

function lastSegment(key: string): string {
  const idx = key.lastIndexOf('.');
  return idx === -1 ? key : key.slice(idx + 1);
}

function isStopLeaf(leaf: string): boolean {
  return STOP_LEAVES.has(leaf.toLowerCase());
}

export interface VisibleSection {
  id: SettingsSection;
  label: string;
}

function makeItem(
  section: VisibleSection,
  sectionLabel: string,
  text: string,
  isSectionTitle: boolean
): SettingsSearchItem {
  return {
    sectionId: section.id,
    sectionLabel,
    label: text,
    keywords: text,
    anchorText: text,
    isSectionTitle,
  };
}

// Whether a dictionary key under `prefix` is a user-facing setting string at all.
function isSearchableKey(fullKey: string, section: VisibleSection, prefix: string): boolean {
  if (!fullKey.startsWith(prefix)) return false;
  if (fullKey.includes('.toast.') || fullKey.includes('.errors.')) return false;
  if (EXCLUDED_KEY_PREFIXES[section.id]?.some((p) => fullKey.startsWith(p))) return false;
  const leaf = lastSegment(fullKey);
  // A section's own title/description duplicates the section row; skip to avoid noise.
  return leaf !== 'title' && leaf !== 'description' && !isStopLeaf(leaf);
}

/** The items for one section: its own name, then its settings, with help text folded in. */
function sectionItems(dict: Record<string, string>, section: VisibleSection): SettingsSearchItem[] {
  const items: SettingsSearchItem[] = [];
  const sectionLabel = cleanText(section.label || '');
  const seen = new Set<string>();

  // The section itself is always findable by its own name.
  if (sectionLabel) {
    seen.add(sectionLabel.toLowerCase());
    items.push(makeItem(section, sectionLabel, sectionLabel, true));
  }

  const namespaces = SECTION_NAMESPACES[section.id];
  if (!namespaces) return items;

  // Two passes so secondary (help/hint) text can attach to its base setting.
  const primaries = new Map<string, SettingsSearchItem>();
  const orphanSecondaries: Array<{ base: string; value: string }> = [];

  for (const ns of namespaces) {
    const prefix = `${ns}.`;
    for (const fullKey of Object.keys(dict)) {
      if (!isSearchableKey(fullKey, section, prefix)) continue;

      const value = cleanText(dict[fullKey] ?? '');
      if (!value || !/\p{L}/u.test(value)) continue;

      const relative = fullKey.slice(prefix.length);
      if (SECONDARY_SUFFIX.test(lastSegment(fullKey))) {
        orphanSecondaries.push({ base: relative.replace(SECONDARY_SUFFIX, ''), value });
        continue;
      }

      const dedupeKey = value.toLowerCase();
      if (seen.has(dedupeKey)) continue;
      seen.add(dedupeKey);
      const item = makeItem(section, sectionLabel, value, false);
      primaries.set(relative, item);
      items.push(item);
    }
  }

  // Attach secondary text to its base setting as extra keywords, or index it standalone.
  for (const secondary of orphanSecondaries) {
    const base = primaries.get(secondary.base);
    if (base) {
      base.keywords = `${base.keywords} ${secondary.value}`;
      continue;
    }
    const dedupeKey = secondary.value.toLowerCase();
    if (seen.has(dedupeKey)) continue;
    seen.add(dedupeKey);
    items.push(makeItem(section, sectionLabel, secondary.value, false));
  }
  return items;
}

/**
 * Build the flat list of searchable settings items for the given locale dictionary,
 * limited to the sections the user can open.
 */
export function buildSettingsSearchItems(
  dict: Record<string, string>,
  visibleSections: VisibleSection[]
): SettingsSearchItem[] {
  if (!dict) return [];
  return visibleSections.flatMap((section) => sectionItems(dict, section));
}

/** fuse.js field weights: a section's own name ranks highest, then the label, then help text. */
export function createSettingsFuzzyIndex(
  items: SettingsSearchItem[]
): FuzzyIndex<SettingsSearchItem> {
  return createFuzzyIndex(items, {
    keys: [
      { name: 'label', weight: 3 },
      { name: 'sectionLabel', weight: 2 },
      { name: 'keywords', weight: 1 },
    ],
    threshold: 0.4,
    minMatchCharLength: 2,
  });
}
