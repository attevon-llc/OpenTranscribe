import { describe, it, expect } from 'vitest';
import {
  buildSettingsSearchItems,
  createSettingsFuzzyIndex,
  type VisibleSection,
} from './settingsSearchIndex';
import { defined } from '$testMocks/defined';

const dict: Record<string, string> = {
  // engine-settings namespace
  'settings.engineSettings.title': 'Speaker Engine',
  'settings.engineSettings.families': 'Engine families',
  'settings.engineSettings.familiesHelp': 'Choose which engine families this server may use',
  'settings.engineSettings.save': 'Save', // chrome — excluded
  'settings.engineSettings.saveFailed': 'Save failed', // chrome — excluded
  'settings.engineSettings.toast.saved': 'Saved!', // toast — excluded
  // speaker-identification namespace (speaker detection tab)
  'settings.speakerIdentification.title': 'Speaker Identification',
  'settings.speakerIdentification.source.label': 'Speaker detection',
  // authentication sub-panel (settings.ldap folds into authentication)
  'settings.authentication.title': 'Authentication',
  'settings.ldap.serverUrl': 'LDAP server URL',
  // content-redaction with an enumerated option label (dynamic key in components)
  'settings.contentRedaction.title': 'Content Redaction',
  'settings.contentRedaction.category.pii': 'Personal information',
  // a section NOT in the visible set — must be excluded
  'settings.backup.title': 'Backups',
  'settings.backup.retentionDays': 'Retention days',
};

const visible: VisibleSection[] = [
  { id: 'engine-settings', label: 'Speaker Engine' },
  { id: 'speaker-identification', label: 'Speaker Identification' },
  { id: 'authentication', label: 'Authentication' },
  { id: 'content-redaction', label: 'Content Redaction' },
  // backup intentionally omitted (user can't see it)
];

describe('buildSettingsSearchItems', () => {
  const items = buildSettingsSearchItems(dict, visible);

  it('includes a section-title row for each visible section', () => {
    const titles = items.filter((i) => i.isSectionTitle).map((i) => i.label);
    expect(titles).toEqual(
      expect.arrayContaining(['Speaker Engine', 'Authentication', 'Content Redaction'])
    );
  });

  it('indexes real setting labels into the right section', () => {
    // `toBeTruthy()` on a `.find()` proved the row existed but nothing about it — a row
    // indexed under the wrong section is unreachable from the search results, which is the
    // failure this test is named for. Assert the row's identity.
    expect(items.find((i) => i.label === 'Engine families')).toMatchObject({
      sectionId: 'engine-settings',
      sectionLabel: 'Speaker Engine',
      anchorText: 'Engine families',
      isSectionTitle: false,
    });
    expect(items.find((i) => i.label === 'LDAP server URL')).toMatchObject({
      sectionId: 'authentication',
      isSectionTitle: false,
    });
  });

  it('indexes the speaker-detection setting under the Speaker Identification row', () => {
    expect(items.find((i) => i.label === 'Speaker detection')).toMatchObject({
      sectionId: 'speaker-identification',
      sectionLabel: 'Speaker Identification',
      isSectionTitle: false,
    });
  });

  it('folds settings.ldap.* into the authentication section', () => {
    const ldap = items.find((i) => i.label === 'LDAP server URL');
    expect(ldap?.sectionId).toBe('authentication');
  });

  it('excludes chrome leaves (save/saveFailed/toast)', () => {
    // Three `toBeFalsy()` assertions on `.find()` all pass when `items` is EMPTY, so this
    // test reported green for any bug that broke index building outright — the exact
    // vacuous-exclusion trap. Asserting the complete set of indexed settings proves the
    // exclusions AND that there is something to exclude from.
    const settingLabels = items.filter((i) => !i.isSectionTitle).map((i) => i.label);
    expect(settingLabels).toEqual([
      'Engine families',
      'Speaker detection',
      'LDAP server URL',
      'Personal information',
    ]);
  });

  it('folds Help text into its base setting as keywords, not a separate row', () => {
    const rows = items.filter(
      (i) => i.label === 'Choose which engine families this server may use'
    );
    expect(rows.length).toBe(0);
    const backend = items.find((i) => i.label === 'Engine families');
    expect(backend?.keywords).toContain('Choose which engine families this server may use');
  });

  it('includes enumerated option labels sourced from the key tree', () => {
    expect(items.find((i) => i.label === 'Personal information')).toMatchObject({
      sectionId: 'content-redaction',
      isSectionTitle: false,
    });
  });

  it('respects capability gating — hidden sections are not indexed', () => {
    // Positive control first: without it, both exclusions below pass on an empty index.
    expect(items.map((i) => i.sectionId)).toContain('engine-settings');
    expect(items.map((i) => i.sectionId)).not.toContain('backup');
    expect(items.map((i) => i.label)).not.toContain('Retention days');
    expect(items.map((i) => i.label)).not.toContain('Backups');
  });

  it('is empty for an empty dictionary', () => {
    expect(buildSettingsSearchItems({}, visible).some((i) => !i.isSectionTitle)).toBe(false);
  });
});

describe('createSettingsFuzzyIndex', () => {
  const items = buildSettingsSearchItems(dict, visible);
  const index = createSettingsFuzzyIndex(items);

  it('finds a setting and points at the right section', () => {
    const results = index.search('engine families');
    expect(defined(results[0]).item.sectionId).toBe('engine-settings');
  });

  it('finds a setting via its help text (keywords)', () => {
    const results = index.search('which engine families');
    expect(results.map((r) => r.item.sectionId)).toContain('engine-settings');
  });

  it('tolerates a typo', () => {
    const results = index.search('redaction');
    expect(results.map((r) => r.item.sectionId)).toContain('content-redaction');
  });
});

describe('chat Advanced tab', () => {
  const chatDict: Record<string, string> = {
    'chat.settings.tabs.general': 'Chat',
    'chat.settings.tabs.advanced': 'Advanced features',
    'chat.settings.tabs.advancedIntro': 'Platform-wide retrieval tuning.',
    'chat.settings.defaultMode': 'Default retrieval mode',
    'chat.adminSettings.cacheTtlSeconds': 'Retrieval cache (seconds)',
  };
  const chatVisible: VisibleSection[] = [
    { id: 'chat', label: 'Chat' },
    { id: 'chat-admin', label: 'Advanced features' },
  ];

  it('routes admin tuning and the Advanced tab strings to chat-admin, the rest to chat', () => {
    const items = buildSettingsSearchItems(chatDict, chatVisible);
    const section = (label: string) => items.find((i) => i.label === label)?.sectionId;
    expect(section('Retrieval cache (seconds)')).toBe('chat-admin');
    expect(section('Default retrieval mode')).toBe('chat');
    // The tab's own name is the section row of chat-admin and is not also claimed by chat.
    const advanced = items.filter((i) => i.label === 'Advanced features');
    expect(advanced.map((i) => i.sectionId)).toEqual(['chat-admin']);
  });

  it('indexes nothing for chat-admin when it is not a visible section (non-admin)', () => {
    const items = buildSettingsSearchItems(chatDict, [{ id: 'chat', label: 'Chat' }]);
    expect(items.some((i) => i.sectionId === 'chat-admin')).toBe(false);
    expect(items.some((i) => i.label === 'Retrieval cache (seconds)')).toBe(false);
    expect(items.some((i) => i.label === 'Advanced features')).toBe(false);
  });
});
