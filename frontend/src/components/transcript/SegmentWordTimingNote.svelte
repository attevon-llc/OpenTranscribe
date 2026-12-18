<script lang="ts">
  import { t } from '$stores/app/locale';
</script>

<!-- Beside, not inside, `.segment-text`: the word highlight and click-to-seek count characters of
     that element, which this note must not shift. -->
<span class="word-timing-note" role="note">{$t('transcript.wordTimingsNotRealigned')}</span>

<style>
  .word-timing-note {
    /* The text column of the segment grid, one row below the text, in both layouts. */
    grid-column: -2;
    padding-inline-start: var(--space-3);
    font-size: var(--font-size-xs);
    line-height: 1.3;
    color: var(--text-secondary);
  }
</style>
