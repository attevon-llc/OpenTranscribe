<!--
  Test-only host: Svelte 5 removed `component.$on(...)`, so `createEventDispatcher` events are
  only observable through an `on:event` listener in a consuming component's markup (see
  ChatContextBarTestHost.svelte). The /chat page is that consumer in production.
-->
<script lang="ts">
  import ChatScopeUnavailable from './ChatScopeUnavailable.svelte';

  export let onChoose: () => void = () => {};
  export let onSearchAll: () => void = () => {};
</script>

<ChatScopeUnavailable on:choose={() => onChoose()} on:searchAll={() => onSearchAll()} />
