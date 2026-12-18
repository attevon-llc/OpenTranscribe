<script lang="ts">
  /**
   * A file's processing stages as a waterfall (#1171): when each stage started, how long it
   * waited in the queue versus ran, whether it was retried or failed. The table is the
   * accessible form (the bars are decoration, `aria-hidden`), so a screen reader gets every
   * figure; colour is never the only signal (a failure also reads "Failed").
   */
  import { onMount } from 'svelte';
  import { t } from '$stores/app/locale';
  import { fetchStageTimings } from '$lib/api/stageTimings';
  import {
    buildWaterfall,
    deviceLabelKey,
    formatStageMs,
    stageLabelKey,
    type WaterfallRow,
  } from '$lib/fileDetail/stageWaterfall';

  export let fileUuid: string;

  let rows: WaterfallRow[] = [];
  let status: 'loading' | 'ready' | 'error' = 'loading';

  onMount(() => {
    fetchStageTimings(fileUuid)
      .then((records) => {
        rows = buildWaterfall(records).rows;
        status = 'ready';
      })
      .catch(() => {
        status = 'error';
      });
  });
</script>

<div class="stage-waterfall">
  <h5 class="waterfall-title">{$t('fileProcessing.waterfall.title')}</h5>
  {#if status === 'loading'}
    <p class="waterfall-note" role="status">{$t('fileProcessing.waterfall.loading')}</p>
  {:else if status === 'error'}
    <p class="waterfall-note" role="alert">{$t('fileProcessing.waterfall.error')}</p>
  {:else if !rows.length}
    <p class="waterfall-note">{$t('fileProcessing.waterfall.empty')}</p>
  {:else}
    <table class="waterfall-table">
      <caption class="sr-only">{$t('fileProcessing.waterfall.caption')}</caption>
      <thead>
        <tr>
          <th scope="col">{$t('fileProcessing.waterfall.colStage')}</th>
          <th scope="col">{$t('fileProcessing.waterfall.colStart')}</th>
          <th scope="col">{$t('fileProcessing.waterfall.colDuration')}</th>
          <th scope="col">{$t('fileProcessing.waterfall.colResult')}</th>
          <th scope="col">{$t('fileProcessing.waterfall.colDevice')}</th>
          <th scope="col">
            <span class="sr-only">{$t('fileProcessing.waterfall.colTimeline')}</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {#each rows as row (row.uuid)}
          {@const deviceKey = deviceLabelKey(row.device)}
          <tr data-stage={row.stage} data-failed={row.failed} data-queue={row.isQueueWait}>
            <th scope="row">{$t(stageLabelKey(row.stage))}</th>
            <td dir="ltr">+{formatStageMs(row.startOffsetMs)}</td>
            <td dir="ltr">
              {formatStageMs(row.durationMs)}
              <span class="kind">
                {$t(
                  row.isQueueWait
                    ? 'fileProcessing.waterfall.kindWait'
                    : 'fileProcessing.waterfall.kindRun'
                )}
              </span>
            </td>
            <td>
              {$t(row.failed ? 'fileProcessing.waterfall.failed' : 'fileProcessing.waterfall.done')}
              {#if row.attempt > 1}
                <span class="retry">
                  {$t('fileProcessing.waterfall.retry', { n: row.attempt })}
                </span>
              {/if}
            </td>
            <td>{deviceKey ? $t(deviceKey) : row.device ?? '—'}</td>
            <td class="bar-cell" aria-hidden="true">
              <div class="track" dir="ltr">
                <div
                  class="bar"
                  class:wait={row.isQueueWait}
                  class:failed={row.failed}
                  style="left: {row.leftPct}%; width: {row.widthPct}%"
                ></div>
              </div>
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
  {/if}
</div>

<style>
  .stage-waterfall {
    margin-top: var(--space-4);
  }
  .waterfall-title {
    margin: 0 0 var(--space-2);
    color: var(--text-color);
  }
  .waterfall-note {
    color: var(--text-secondary);
    font-size: var(--font-size-md);
  }
  .waterfall-table {
    width: 100%;
    border-collapse: collapse;
    font-size: var(--font-size-sm);
    color: var(--text-color);
  }
  .waterfall-table th,
  .waterfall-table td {
    padding: var(--space-1) var(--space-2);
    text-align: start;
    border-bottom: 1px solid var(--border-color);
    font-weight: normal;
    white-space: nowrap;
  }
  .waterfall-table thead th {
    color: var(--text-secondary);
  }
  .bar-cell {
    width: 40%;
    min-width: 120px;
  }
  .track {
    position: relative;
    height: 10px;
    background: var(--surface-color);
    border-radius: var(--radius-sm);
  }
  .bar {
    position: absolute;
    top: 0;
    bottom: 0;
    border-radius: var(--radius-sm);
    background: var(--primary-color);
  }
  .bar.wait {
    background: repeating-linear-gradient(
      45deg,
      var(--border-color),
      var(--border-color) 3px,
      transparent 3px,
      transparent 6px
    );
    outline: 1px solid var(--border-color);
  }
  .bar.failed {
    background: var(--error-color);
  }
  .kind,
  .retry {
    margin-inline-start: var(--space-1);
    color: var(--text-secondary);
  }
</style>
