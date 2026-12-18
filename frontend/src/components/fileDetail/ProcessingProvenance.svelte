<script lang="ts">
  /**
   * How a file was processed (#1229): one row per step, rendered from the backend's
   * display-ready `processing_steps`. Nothing is derived here: provider names come
   * pre-formatted, and a step the backend could not record says so instead of guessing.
   */
  import { locale, t } from '$stores/app/locale';
  import { languageName } from '$lib/fileDetail/audioTracks';
  import type { AsrRoutingReason, ProcessingStep } from '$lib/types/media';
  import Badge from '$components/ui/Badge.svelte';

  export let steps: ProcessingStep[] = [];

  const STEP_KEYS: Record<ProcessingStep['step'], string> = {
    transcription: 'fileProcessing.step.transcription',
    diarization: 'fileProcessing.step.diarization',
    voiceprints: 'fileProcessing.step.voiceprints',
    summary: 'fileProcessing.step.summary',
    topics: 'fileProcessing.step.topics',
    speaker_names: 'fileProcessing.step.speakerNames',
  };
  const STATUS_KEYS: Record<Exclude<ProcessingStep['status'], 'done'>, string> = {
    off: 'fileProcessing.status.off',
    not_run: 'fileProcessing.status.notRun',
    not_recorded: 'fileProcessing.status.notRecorded',
  };
  const TIMING_KEYS: Record<NonNullable<ProcessingStep['timing']>, string> = {
    word: 'fileProcessing.timing.word',
    segment: 'fileProcessing.timing.segment',
    none: 'fileProcessing.timing.none',
  };
  // The reasons that mean "Whisper ran where Parakeet could have", or that the model could not
  // do the asked task: the others (the user's
  // own choice, Parakeet running for speed) need no explanation.
  const ROUTING_NOTICE_KEYS: Partial<Record<AsrRoutingReason, string>> = {
    lid_unsupported_language: 'asrRouting.notice.lid_unsupported_language',
    lid_low_confidence: 'asrRouting.notice.lid_low_confidence',
    lid_recheck: 'asrRouting.notice.lid_recheck',
    auto_language_not_supported: 'asrRouting.notice.auto_language_not_supported',
    auto_task_translate: 'asrRouting.notice.auto_task_translate',
    auto_vocabulary: 'asrRouting.notice.auto_vocabulary',
    translate_unsupported: 'asrRouting.notice.translate_unsupported',
  };

  function routingNotice(row: ProcessingStep): string | null {
    if (row.step !== 'transcription' || row.status !== 'done' || !row.routing) return null;
    return ROUTING_NOTICE_KEYS[row.routing] ?? null;
  }

  const FORCED_PREFIX = 'language_forced:';

  // Run warnings the engine reported: what ran differently from what was asked.
  function warningNotices(
    row: ProcessingStep,
    translate: (key: string, vars?: Record<string, unknown>) => string,
    uiLocale: string
  ): { code: string; text: string }[] {
    if (row.step !== 'transcription' || row.status !== 'done') return [];
    return (row.asr_warnings ?? []).flatMap((code) => {
      if (code === 'vocabulary_not_applied') {
        return [{ code, text: translate('asrWarning.vocabulary_not_applied') }];
      }
      if (code.startsWith(FORCED_PREFIX)) {
        const asked = code.slice(FORCED_PREFIX.length);
        const language = languageName(asked, uiLocale) ?? asked;
        return [{ code, text: translate('asrWarning.language_forced', { language }) }];
      }
      return [];
    });
  }
</script>

{#if steps.length}
  <ul class="processing-steps" aria-label={$t('fileProcessing.listLabel')}>
    {#each steps as row (row.step)}
      <li class="step-row" data-step={row.step} data-status={row.status}>
        <span class="step-name">{$t(STEP_KEYS[row.step])}</span>
        <span class="step-detail">
          {#if row.status === 'done'}
            {#if row.provider_display}
              <bdi class="provider">{row.provider_display}</bdi>
            {/if}
            {#if row.model}
              <bdi class="model">{row.model}</bdi>
            {/if}
            {#if row.where === 'server'}
              <Badge variant="info">{$t('fileProcessing.where.server')}</Badge>
            {:else if row.where === 'cloud'}
              <Badge variant="warning">{$t('fileProcessing.where.cloud')}</Badge>
            {:else}
              <span class="muted">{$t('fileProcessing.whereNotRecorded')}</span>
            {/if}
            {#if row.timing}
              <Badge>{$t(TIMING_KEYS[row.timing])}</Badge>
            {/if}
            {#if row.step === 'transcription' && row.word_timing}
              <Badge title={row.word_timing}>{$t('fileProcessing.wordTiming.aligned')}</Badge>
            {/if}
          {:else}
            <span class="muted">{$t(STATUS_KEYS[row.status])}</span>
          {/if}
        </span>
        {#if routingNotice(row)}
          <span class="routing-notice" role="note" data-routing={row.routing}>
            {$t(routingNotice(row) ?? '')}
          </span>
        {/if}
        {#each warningNotices(row, $t, $locale) as warning (warning.code)}
          <span class="routing-notice" role="note" data-warning={warning.code}>
            {warning.text}
          </span>
        {/each}
      </li>
    {/each}
  </ul>
{/if}

<style>
  .processing-steps {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    gap: var(--space-1-5);
  }

  .step-row {
    display: grid;
    grid-template-columns: minmax(8rem, max-content) 1fr;
    gap: var(--space-1) var(--space-3);
    align-items: baseline;
    font-size: var(--font-size-sm);
  }

  .step-name {
    color: var(--text-secondary);
    font-weight: var(--font-weight-medium);
  }

  .step-detail {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1-5);
    align-items: baseline;
    color: var(--text-color);
    min-width: 0;
  }

  .provider {
    font-weight: var(--font-weight-semibold);
  }

  .model {
    font-family: var(--font-mono);
    font-size: var(--font-size-xs);
    overflow-wrap: anywhere;
  }

  .routing-notice {
    grid-column: 2;
    color: var(--text-secondary);
    font-size: var(--font-size-xs);
  }

  .muted {
    color: var(--text-secondary);
    font-style: italic;
  }
</style>
