<!--
  PurgeProgress.svelte — follows one purge task and renders its report.

  Starts following when mounted and stops when destroyed, so the owner mounts it only while the
  report is wanted. `onDone` fires once, with the terminal status, so a caller can reload its list.
-->
<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import PurgeReport from '$components/privacy/PurgeReport.svelte';
  import { isTerminalPurgeState, type PurgeStatus } from '$lib/api/privacy';
  import { followPurge } from '$lib/privacy/purgeFollow';

  export let taskId: string;
  export let onDone: (status: PurgeStatus) => void = () => {};
  export let pollMs: number | undefined = undefined;

  let status: PurgeStatus = {
    task_id: taskId,
    status: 'pending',
    counts: null,
    residual: null,
    residual_ok: null,
    residual_unverified: [],
    audit: [],
  };
  let following = true;
  let stop: (() => void) | null = null;

  onMount(() => {
    stop = followPurge(
      taskId,
      (next) => {
        status = next;
        if (isTerminalPurgeState(next.status)) {
          following = false;
          onDone(next);
        }
      },
      { pollMs, onGiveUp: () => (following = false) }
    );
  });
  onDestroy(() => stop?.());
</script>

<div data-testid="purge-progress">
  <PurgeReport {status} {following} />
</div>
