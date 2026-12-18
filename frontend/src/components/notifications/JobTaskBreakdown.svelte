<script lang="ts">
  import { t } from '$stores/app/locale';
  import { formatCompactDuration } from '$lib/utils/formatting';
  import {
    JOB_STEP_KEYS,
    JOB_TASK_KEYS,
    JOB_TASK_STATE_KEYS,
    JOB_TIER_KEYS,
    labelFor,
  } from '$lib/i18n/keyMaps';
  import type { JobTier, TaskState } from '$lib/notifications/processingJob';
  import TaskStateGlyph from './TaskStateGlyph.svelte';

  /**
   * Per-tier timing for one processing card. Diarization is listed as a transcription
   * step, not as a task of its own.
   */
  export let tiers: JobTier[];
  export let id: string;

  function timing(state: TaskState, seconds: number | null): string {
    return state === 'done' && seconds !== null
      ? formatCompactDuration(seconds)
      : $t(JOB_TASK_STATE_KEYS[state]);
  }
</script>

<div class="job-breakdown" {id}>
  {#each tiers as tier (tier.key)}
    <section class="tier state-{tier.state}">
      <h5 class="line tier-head">
        <TaskStateGlyph state={tier.state} />
        <span class="label">{$t(JOB_TIER_KEYS[tier.key])}</span>
        <span class="time">{$t(JOB_TASK_STATE_KEYS[tier.state])}</span>
      </h5>
      {#if tier.tasks.length > 0}
        <ul class="task-list">
          {#each tier.tasks.filter((task) => task.key !== 'diarization') as task (task.key)}
            <li class="task-row state-{task.state}">
              <div class="line">
                <TaskStateGlyph state={task.state} />
                <span class="label">{$t(JOB_TASK_KEYS[task.key])}</span>
                <span class="time">{timing(task.state, task.durationSeconds)}</span>
              </div>
              {#if task.state === 'failed' && task.message}
                <p class="task-message" dir="auto">{task.message}</p>
              {/if}
              {#if task.subtasks.length > 0}
                <ul class="sub-list">
                  {#each task.subtasks as sub (sub.key)}
                    <li class="line sub state-{sub.state}">
                      <TaskStateGlyph state={sub.state} />
                      <span class="label">{labelFor($t, JOB_STEP_KEYS, sub.key)}</span>
                      <span class="time">{timing(sub.state, sub.durationSeconds)}</span>
                    </li>
                  {/each}
                </ul>
              {/if}
            </li>
          {/each}
        </ul>
      {/if}
    </section>
  {/each}
</div>

<style>
  .job-breakdown {
    margin-top: var(--space-2);
    padding: var(--space-2) var(--space-2-5);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background: var(--surface-color);
  }

  .task-list,
  .sub-list {
    list-style: none;
    margin: 0;
    padding: 0;
  }

  .tier + .tier {
    margin-top: var(--space-2);
    padding-top: var(--space-2);
    border-top: 1px solid var(--border-color);
  }

  .tier-head {
    margin: 0 0 var(--space-1);
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-semibold);
  }

  .task-list {
    padding-inline-start: var(--space-2);
  }

  .task-row + .task-row {
    margin-top: var(--space-1);
  }

  .sub-list {
    margin-top: var(--space-0-5);
    padding-inline-start: var(--space-5);
  }

  .line {
    display: flex;
    align-items: center;
    gap: var(--space-1-5);
    font-size: var(--font-size-xs);
    line-height: var(--line-height-snug);
    color: var(--text-color);
  }

  .line.sub {
    color: var(--text-secondary);
  }

  .label {
    flex: 1;
    min-width: 0;
    font-weight: var(--font-weight-medium);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .sub .label {
    font-weight: var(--font-weight-regular);
  }

  .time {
    flex-shrink: 0;
    font-variant-numeric: tabular-nums;
    color: var(--text-secondary);
  }

  .state-failed > .line .time,
  .line.state-failed .time {
    color: var(--error-text);
  }

  .task-message {
    margin: var(--space-0-5) 0 0;
    padding-inline-start: var(--space-5);
    font-size: var(--font-size-xs);
    color: var(--error-text);
    overflow-wrap: anywhere;
  }
</style>
