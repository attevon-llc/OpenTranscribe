<script lang="ts">
  // Test host: turns FileHeader's `cancelled` event into a callback prop.
  import FileHeader from './FileHeader.svelte';
  import type { MediaFileDetail } from '$lib/types/media';

  export let file: MediaFileDetail;
  export let sharedPermission: string | null = null;
  export let oncancelled: () => void = () => {};
</script>

<FileHeader {file} {sharedPermission} on:cancelled={() => oncancelled()} />
