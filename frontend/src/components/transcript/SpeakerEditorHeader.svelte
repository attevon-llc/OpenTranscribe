<script lang="ts">
  import InfoIcon from '$components/ui/InfoIcon.svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import { t } from '$stores/locale';

  export let speakerNamesChanged = false;
</script>

<div class="speaker-editor-header">
  <h4>
    {$t('transcript.editSpeakerNames')}
    {#if speakerNamesChanged}
      <span
        class="unsaved-indicator"
        role="img"
        aria-label={$t('transcript.unsavedChanges')}
        title={$t('transcript.unsavedChanges')}
      >
        <MenuIcon name="dot" size={10} />
      </span>
    {/if}
  </h4>

  <!-- Confidence Legend - Compact Info Icon -->
  <div class="legend-info-container">
    <span class="legend-title">{$t('transcript.colorLegend')}</span>
    <div class="legend-info-wrapper">
      <button class="legend-info-icon" title={$t('transcript.clickToSeeConfidenceColors')}>
        <InfoIcon />
      </button>
      <div class="legend-tooltip">
        <div class="legend-item">
          <span class="legend-color" style="background-color: var(--success-color);"></span>
          {$t('transcript.highConfidence')}
        </div>
        <div class="legend-item">
          <span class="legend-color" style="background-color: var(--warning-color);"></span>
          {$t('transcript.mediumConfidence')}
        </div>
        <div class="legend-item">
          <span class="legend-color" style="background-color: var(--error-color);"></span>
          {$t('transcript.lowConfidence')}
        </div>
      </div>
    </div>
  </div>
</div>

<style>
  .speaker-editor-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: var(--space-4);
  }

  .legend-info-container {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--font-size-body);
  }

  .legend-title {
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .legend-info-wrapper {
    position: relative;
    display: inline-block;
  }

  .legend-info-icon {
    background: none;
    border: none;
    color: var(--primary-on-surface);
    cursor: pointer;
    padding: var(--space-0-5);
    border-radius: var(--radius-round);
    transition: all var(--duration-base) ease;
  }

  .legend-info-icon:hover {
    background-color: var(--surface-hover);
  }

  .legend-tooltip {
    display: none;
    position: absolute;
    top: 100%;
    inset-inline-start: 50%;
    transform: translateX(-50%);
    background: var(--surface-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    box-shadow: var(--shadow-lg);
    z-index: var(--z-dropdown);
    padding: var(--space-3);
    min-width: 200px;
    margin-top: var(--space-1);
  }

  .legend-info-wrapper:hover .legend-tooltip {
    display: block;
  }

  .legend-item {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    color: var(--text-secondary);
    margin-bottom: var(--space-2);
    font-size: var(--font-size-sm);
  }

  .legend-item:last-child {
    margin-bottom: 0;
  }

  .legend-color {
    width: 12px;
    height: 12px;
    border-radius: var(--radius-sm);
    display: inline-block;
  }

  .speaker-editor-header h4 {
    margin: 0;
    font-size: var(--font-size-base);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  /* Unsaved changes indicator (yellow dot) - matches AI Prompts modal */
  .unsaved-indicator {
    display: inline-flex;
    align-items: center;
    color: var(--warning-text);
    margin-inline-start: var(--space-2);
    animation: pulse 2s infinite;
  }

  @keyframes pulse {
    0%,
    100% {
      opacity: 1;
    }
    50% {
      opacity: 0.5;
    }
  }
</style>
