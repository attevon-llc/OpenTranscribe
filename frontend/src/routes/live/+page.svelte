<script lang="ts">
  import { t } from '$stores/locale';
  import LiveSessionView from '$components/live/LiveSessionView.svelte';
</script>

<svelte:head>
  <title>{$t('live.page.title')}</title>
</svelte:head>

<LiveSessionView />
