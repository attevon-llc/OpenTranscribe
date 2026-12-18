<!-- Test host: Svelte 5 cannot observe a legacy dispatched event except through a consumer's markup. -->
<script lang="ts">
  import type { DiarizationSource } from '$lib/api/transcriptionSettings';
  import type { PipelineView } from '$lib/api/pipeline';
  import type { DiarizerChoice, SavedProviderRow } from '$lib/settings/asrCapabilities';
  import type { SettingsSection } from '$stores/settings/settingsModalStore';
  import SpeakerDetectionProviderCard from './SpeakerDetectionProviderCard.svelte';

  export let diarizationSource: DiarizationSource = 'provider';
  export let diarizationAsrConfigUuid: string | null = null;
  export let pipeline: PipelineView | null = null;
  export let choices: DiarizerChoice[] = [];
  export let saved: SavedProviderRow[] = [];
  export let locked = false;
  export let keyEnabled = true;
  export let onNavigate: (section: SettingsSection) => void = () => {};
</script>

<SpeakerDetectionProviderCard
  bind:diarizationSource
  bind:diarizationAsrConfigUuid
  {pipeline}
  {choices}
  {saved}
  {locked}
  {keyEnabled}
  on:navigate={(e) => onNavigate(e.detail)}
/>
<output data-testid="host-source">{diarizationSource}</output>
<output data-testid="host-uuid">{diarizationAsrConfigUuid ?? ''}</output>
