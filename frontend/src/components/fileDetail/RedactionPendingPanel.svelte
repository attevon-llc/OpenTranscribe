<script lang="ts">
  /**
   * Placeholder shown in the transcript column while redaction detection is
   * still running and the transcript is therefore withheld.
   */
  import { t } from '$stores/app/locale';
</script>

<div class="redaction-pending">
  <div class="redaction-pending-chip">
    <span class="chip-dot"></span>
    {$t('settings.contentRedaction.processingChip')}
  </div>
  <p class="redaction-pending-msg">{$t('settings.contentRedaction.processingMessage')}</p>
</div>

<style>
  .redaction-pending {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: var(--space-3);
    padding: var(--space-12) var(--space-4);
    text-align: center;
  }
  .redaction-pending-chip {
    display: inline-flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-1-5) var(--space-3-5);
    border-radius: var(--radius-pill);
    background: rgba(var(--primary-color-rgb), 0.12);
    color: var(--primary-on-surface);
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-semibold);
  }
  .redaction-pending-chip .chip-dot {
    width: 8px;
    height: 8px;
    border-radius: var(--radius-round);
    background: var(--primary-color);
    animation: redaction-pulse 1.2s ease-in-out infinite;
  }
  @keyframes redaction-pulse {
    0%,
    100% {
      opacity: 0.4;
    }
    50% {
      opacity: 1;
    }
  }
  .redaction-pending-msg {
    color: var(--text-secondary);
    font-size: var(--font-size-md);
    max-width: 360px;
  }
</style>
