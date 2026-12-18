<script lang="ts">
  import type { Collection } from '$lib/types/collection';
  import type { TagSuggestion, CollectionSuggestion } from '$lib/api/suggestions';
  import type { FileDetailState } from '$lib/fileDetail/fileDetailData';
  import type { SpeakerItem } from '$lib/fileDetail/speakerNames';
  import { transcriptStore } from '$stores/transcript/transcriptStore';
  import SpeakerEditorPanel from '$components/transcript/SpeakerEditorPanel.svelte';
  import TagsSection from '$components/tags/TagsSection.svelte';
  import CollectionsSection from '$components/collections/CollectionsSection.svelte';
  import AnalyticsSection from '$components/fileDetail/AnalyticsSection.svelte';
  import AudioTracksNotice from '$components/fileDetail/AudioTracksNotice.svelte';
  import MetadataDisplay from '$components/fileDetail/MetadataDisplay.svelte';
  import ProcessingSection from '$components/fileDetail/ProcessingSection.svelte';

  export let file: FileDetailState;
  export let canEdit = false;
  export let diarizationDisabled = false;
  export let isEditingSpeakers = false;
  export let speakerList: SpeakerItem[] = [];
  export let speakerNamesChanged = false;
  export let savingSpeakers = false;
  export let collections: Collection[] = [];
  export let aiTagSuggestions: TagSuggestion[] = [];
  export let aiCollectionSuggestions: CollectionSuggestion[] = [];
  export let isTagsExpanded = false;
  export let isCollectionsExpanded = false;
  export let isAnalyticsExpanded = false;
  export let showMetadata = false;
</script>

<!-- Issue #748 §5.5: the speaker editor REPLACES Tags/Collections/File-details
     while open (you don't edit tags while you're editing speakers) — Analytics
     stays visible, since it is the speaker context being labelled against (J7). -->
{#if isEditingSpeakers && !diarizationDisabled}
  <SpeakerEditorPanel
    {file}
    {speakerList}
    {speakerNamesChanged}
    {savingSpeakers}
    on:speakerNameChanged
    on:speakerUpdate
    on:speakersMerged
    on:saveSpeakerNames
    on:segmentClick
    on:loadUpTo
  />
{:else}
  <TagsSection {file} {canEdit} bind:isTagsExpanded {aiTagSuggestions} on:tagsUpdated />

  <CollectionsSection
    bind:collections
    fileId={file?.uuid}
    bind:isExpanded={isCollectionsExpanded}
    {aiCollectionSuggestions}
    on:collectionsUpdated
  />
{/if}

<AnalyticsSection
  {file}
  bind:isAnalyticsExpanded
  {speakerList}
  transcriptStore={$transcriptStore}
  {diarizationDisabled}
/>

{#if !isEditingSpeakers}
  <AudioTracksNotice
    streams={file?.audio_streams}
    chosen={file?.audio_stream_index}
    detectedLanguage={file?.language}
    mismatch={file?.audio_language_mismatch === true}
    trackLanguage={file?.audio_track_language}
    canReprocess={canEdit && file?.hold?.held !== true}
    on:chooseTrack
  />
  <MetadataDisplay {file} bind:showMetadata />
  <ProcessingSection steps={file?.processing_steps ?? []} fileUuid={file?.uuid ?? ''} />
{/if}
