<script lang="ts">
  import InfoTip from '$components/settings/transcription/InfoTip.svelte';
  import LazySection from '$components/settings/LazySection.svelte';
  import SettingsSectionShell from '$components/settings/modal/SettingsSectionShell.svelte';
  import RecordingSettingsPanel from '$components/settings/modal/RecordingSettingsPanel.svelte';
  import { sectionLoaders } from '$lib/settings/sectionLoaders';
  import { capOn } from '$lib/settings/sidebarSections';
  import {
    sidebarRowFor,
    speakerIdTabFor,
    transcriptionTabFor,
    watchSourcesTabFor,
  } from '$lib/settings/sectionAliases';
  import type { RecordingForm } from '$lib/settings/recordingForm';
  import type { SectionAccess } from '$lib/settings/sectionCapabilities';
  import type { CapabilitiesState } from '$stores/capabilities';
  import type { SettingsSection } from '$stores/settingsModalStore';
  import { t } from '$stores/locale';

  /** The sections every signed-in user can open: account, transcription, AI and privacy. */
  export let activeSection: SettingsSection;
  export let effectiveActiveSection: string;
  export let isAdmin: boolean;
  export let isSuperAdmin: boolean;
  export let capState: CapabilitiesState;
  export let recordingForm: RecordingForm;
  export let transcriptionAccess: SectionAccess['transcription'];
  export let speakerIdAccess: SectionAccess['speakerId'];
  export let privacyAccess: SectionAccess['privacy'];
  export let onSwitch: (section: SettingsSection) => void;

  function onAISettingsChange() {
    // Handler for AI settings changes - can be extended for additional logic
  }
</script>

<!-- Profile Section -->
{#if effectiveActiveSection === 'profile'}
  <LazySection load={sectionLoaders.profile} let:Component>
    <Component />
  </LazySection>
{/if}

<!-- Recording Settings Section -->
{#if activeSection === 'recording'}
  <SettingsSectionShell
    title={$t('settings.recording.title')}
    description={$t('settings.recording.description')}
  >
    <RecordingSettingsPanel form={recordingForm} />
  </SettingsSectionShell>
{/if}

<!-- Audio Extraction Settings Section -->
{#if activeSection === 'audio-extraction'}
  <SettingsSectionShell
    title={$t('settings.audioExtraction.title')}
    description={$t('settings.audioExtraction.description')}
  >
    <LazySection load={sectionLoaders.audioExtraction} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Processing pipeline: read-only view of how the next recording is processed. Mounted
   only while open, so every visit reads the current plan. -->
{#if activeSection === 'processing-pipeline'}
  <SettingsSectionShell
    title={$t('settings.pipeline.title')}
    description={$t('settings.pipeline.description')}
  >
    <LazySection load={sectionLoaders.pipeline} let:Component>
      <Component on:navigate={(e: CustomEvent<SettingsSection>) => onSwitch(e.detail)} />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Transcription: language, provider and model, vocabulary, accuracy (tabs).
   asr-provider and custom-vocabulary are kept as ids and open their tab. -->
{#if sidebarRowFor(activeSection) === 'transcription'}
  <SettingsSectionShell
    title={$t('settings.transcription.title')}
    description={$t('settings.transcription.description')}
  >
    <LazySection load={sectionLoaders.transcription} let:Component>
      <Component
        {...transcriptionAccess}
        initialTab={transcriptionTabFor(activeSection) ?? 'tx-language'}
      />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Speaker Identification: detection, voice attributes, engine, maintenance (tabs).
   speaker-attributes and engine-settings are kept as ids and open their tab. -->
{#if sidebarRowFor(activeSection) === 'speaker-identification'}
  <SettingsSectionShell
    title={$t('settings.speakerIdentification.title')}
    description={$t('settings.speakerIdentification.description')}
  >
    <LazySection load={sectionLoaders.speakerIdentification} let:Component>
      <Component
        {...speakerIdAccess}
        embeddingCap={capOn(capState, 'admin.embedding_migration')}
        initialTab={speakerIdTabFor(activeSection) ?? 'spk-detection'}
        on:navigate={(e: CustomEvent<SettingsSection>) => onSwitch(e.detail)}
      />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Organization Context Section -->
{#if activeSection === 'organization-context'}
  <SettingsSectionShell
    title={$t('settings.orgContext.title')}
    description={$t('settings.orgContext.description')}
  >
    <InfoTip slot="tip" label={$t('settings.orgContext.howItWorks')}>
      <strong>{$t('settings.orgContext.howItWorks')}</strong>
      <ul>
        <li>{$t('settings.orgContext.howItWorks1')}</li>
        <li>{$t('settings.orgContext.howItWorks2')}</li>
        <li>{$t('settings.orgContext.howItWorks3')}</li>
        <li>{$t('settings.orgContext.howItWorks4')}</li>
      </ul>
    </InfoTip>
    <LazySection load={sectionLoaders.organizationContext} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Download Settings Section -->
{#if activeSection === 'download'}
  <SettingsSectionShell
    title={$t('settings.download.title')}
    description={$t('settings.download.description')}
  >
    <LazySection load={sectionLoaders.download} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Media Sources Settings Section -->
{#if activeSection === 'media-sources'}
  <SettingsSectionShell
    title={$t('settings.mediaSources.title')}
    description={$t('settings.mediaSources.description')}
  >
    <LazySection load={sectionLoaders.mediaSources} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Watch Sources Settings Section -->
{#if sidebarRowFor(activeSection) === 'watch-sources'}
  <SettingsSectionShell
    title={$t('settings.watchSources.title')}
    description={$t('settings.watchSources.description')}
  >
    <LazySection load={sectionLoaders.watchSources} let:Component>
      <Component initialTab={watchSourcesTabFor(activeSection) ?? 'sources'} />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- AI Prompts Section -->
{#if activeSection === 'ai-prompts'}
  <SettingsSectionShell
    title={$t('settings.aiPrompts.title')}
    description={$t('settings.aiPrompts.description')}
  >
    <LazySection load={sectionLoaders.prompts} let:Component>
      <Component onSettingsChange={onAISettingsChange} />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- LLM Provider Section -->
{#if activeSection === 'llm-provider'}
  <SettingsSectionShell
    title={$t('settings.llmProvider.title')}
    description={$t('settings.llmProvider.description')}
  >
    <LazySection load={sectionLoaders.llm} let:Component>
      <Component onSettingsChange={onAISettingsChange} {isAdmin} />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- AI usage: tokens against the limits (issue #790) -->
{#if activeSection === 'llm-usage'}
  <SettingsSectionShell
    title={$t('settings.llmUsage.title')}
    description={$t('settings.llmUsage.description')}
  >
    <LazySection load={sectionLoaders.llmUsage} let:Component>
      <Component {isAdmin} />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Auto-Labeling Section -->
{#if activeSection === 'auto-labeling'}
  <SettingsSectionShell title={$t('autoLabel.title')} description={$t('autoLabel.description')}>
    <LazySection load={sectionLoaders.autoLabel} let:Component>
      <Component />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Privacy & Redaction: per-user preference tab + admin policy tab.
   'redaction-policy' is kept as a section id (settings search, deep links)
   and opens the policy tab of this same panel. -->
{#if activeSection === 'content-redaction' || activeSection === 'redaction-policy'}
  <SettingsSectionShell title={$t('settings.privacyRedaction.title')}>
    <LazySection load={sectionLoaders.privacyRedaction} let:Component>
      <Component
        {isAdmin}
        {isSuperAdmin}
        userCap={privacyAccess.userCap}
        policyCap={privacyAccess.policyCap}
        initialTab={activeSection === 'redaction-policy' ? 'policy' : 'personal'}
      />
    </LazySection>
  </SettingsSectionShell>
{/if}

<!-- Chat: per-user defaults + (admin) platform tuning, as tabs.
   'chat-admin' is kept as a section id so the settings search and any
   existing deep link still resolve — it just opens the Advanced tab
   of the same panel instead of a second sidebar entry. -->
{#if activeSection === 'chat' || activeSection === 'chat-admin'}
  <SettingsSectionShell title={$t('chat.settings.title')}>
    <LazySection load={sectionLoaders.chat} let:Component>
      <Component
        {isAdmin}
        initialTab={activeSection === 'chat-admin' && isAdmin ? 'chat-advanced' : 'chat-general'}
      />
    </LazySection>
  </SettingsSectionShell>
{/if}
