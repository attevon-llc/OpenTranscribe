<script lang="ts">
  // Test stand-in for a lazy section panel: raises the events the Settings modal listens for.
  import { createEventDispatcher, onMount } from 'svelte';

  const dispatch = createEventDispatcher();
  let confirmed = false;

  onMount(() => {
    dispatch('countchange', 7);
    dispatch('requestConfirm', {
      title: 'Stub title',
      message: 'Stub message',
      callback: () => (confirmed = true),
    });
    dispatch('openDetails', 'performance');
  });
</script>

<span data-testid="stub-confirmed">{confirmed}</span>
