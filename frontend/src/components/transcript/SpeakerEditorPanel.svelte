<script lang="ts">
  import type { TranscriptSourceFile } from '$lib/types/media';
  import type { SpeakerEditorEntry } from '$lib/types/speaker';
  import { createEventDispatcher } from 'svelte';
  import { slide } from 'svelte/transition';
  import { ordinalsForSpeakers } from '$lib/transcriptCore/speakerPalette';
  import SpeakerMerge from '$components/transcript/SpeakerMerge.svelte';
  import SpeakerEditorHeader from '$components/transcript/SpeakerEditorHeader.svelte';
  import SpeakerEditorRow from '$components/transcript/SpeakerEditorRow.svelte';
  import SpeakerSaveBar from '$components/transcript/SpeakerSaveBar.svelte';
  import SpeakerPrivacyNotice from '$components/privacy/SpeakerPrivacyNotice.svelte';
  import FileVoiceprintConsent from '$components/privacy/FileVoiceprintConsent.svelte';
  import { user } from '$stores/auth/auth';
  import { t } from '$stores/locale';
  import { isImportedTranscript } from '$lib/media/hasPlayableMedia';

  export let file: TranscriptSourceFile | null = null;
  export let speakerList: SpeakerEditorEntry[] = [];
  $: speakerOrdinals = ordinalsForSpeakers(speakerList, file?.transcript_segments ?? []);
  export let speakerNamesChanged: boolean = false;
  export let savingSpeakers: boolean = false;

  const dispatch = createEventDispatcher();

  // Create a reactive key based on speakerList to force re-renders of speaker sections
  // This ensures Edit Speakers and Merge Speakers sections update when speakers change
  $: showsGender = speakerList.some((s) => s.predicted_gender && s.predicted_gender !== 'unknown');
  $: speakerListKey = speakerList.map((s) => s.uuid).join('-');

  function handleSpeakersMerged() {
    // Dispatch event to parent to refresh speakers and transcript data
    dispatch('speakersMerged');
  }
</script>

<div class="speaker-editor-container" transition:slide={{ duration: 200 }}>
  <SpeakerEditorHeader {speakerNamesChanged} />

  {#if isImportedTranscript(file)}
    <p class="imported-no-voiceprint" data-testid="imported-no-voiceprint-notice">
      {$t('transcript.importedNoVoiceprint')}
    </p>
  {:else}
    <SpeakerPrivacyNotice fileUuid={file?.uuid} show={showsGender ? 'both' : 'voiceprints'} />
  {/if}
  {#if file?.uuid && !isImportedTranscript(file)}
    <FileVoiceprintConsent
      fileUuid={file.uuid}
      state={file.voiceprint_consent ?? 'unspecified'}
      isOwner={!!file.user_id && file.user_id === $user?.uuid}
    />
  {/if}

  <!-- Speaker Merge UI and Edit Speakers - keyed by speakerListKey to force re-render when speakers change -->
  {#key speakerListKey}
    {#if speakerList && speakerList.length > 1}
      <SpeakerMerge
        speakers={speakerList}
        transcriptSegments={file?.transcript_segments || []}
        on:merged={handleSpeakersMerged}
      />
    {/if}

    {#if speakerList && speakerList.length > 0}
      <div class="speaker-list">
        {#each speakerList as speaker (speaker.uuid)}
          <SpeakerEditorRow
            bind:speaker
            ordinal={speakerOrdinals.get(speaker.uuid) ?? 1}
            on:speakerNameChanged
            on:speakerUpdate
            on:segmentClick
            on:loadUpTo
          />
        {/each}
        <SpeakerSaveBar {speakerNamesChanged} {savingSpeakers} on:saveSpeakerNames />
      </div>
    {:else}
      <p>{$t('transcript.noSpeakersFound')}</p>
    {/if}
  {/key}
</div>

<style>
  .imported-no-voiceprint {
    margin: var(--space-2) 0;
    font-size: var(--font-size-md);
    color: var(--text-secondary);
  }

  .speaker-editor-container {
    margin-top: var(--space-5);
    padding: var(--space-5);
    background: var(--background-secondary);
    border-radius: var(--radius-lg);
    border: 1px solid var(--border-color);
  }

  .speaker-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }
</style>
