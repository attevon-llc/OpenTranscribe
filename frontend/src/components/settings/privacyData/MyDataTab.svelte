<!--
  MyDataTab.svelte — "My data": a person's own consent, exports, requests and account erasure.
  Everyone sees this tab; each card makes its own requests and renders what the server says.
-->
<script lang="ts">
  import MyConsentCard from './MyConsentCard.svelte';
  import ExportPanel from './ExportPanel.svelte';
  import MyRequestsPanel from './MyRequestsPanel.svelte';
  import AccountErasureCard from '$components/settings/AccountErasureCard.svelte';
</script>

<div class="my-data" data-testid="privacy-my-data-tab">
  <MyConsentCard />
  <ExportPanel />
  <MyRequestsPanel />
  <AccountErasureCard />
</div>

<style>
  .my-data {
    display: flex;
    flex-direction: column;
    gap: var(--settings-card-gap);
  }
</style>
