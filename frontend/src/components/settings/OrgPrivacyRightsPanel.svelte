<!--
  OrgPrivacyRightsPanel.svelte — an organization administrator's data rights: who in the
  organization has consented to voice identification, and the organization's data subject requests.

  The same two panels the instance administrator uses on the Privacy & data rights section, aimed
  at the organization routes (`/org-admin/privacy/*`): the server limits both lists to the caller's
  organization and refuses a support-access grant, so nothing here scopes the data.
-->
<script lang="ts">
  import ConsentTab from './privacyData/ConsentTab.svelte';
  import RequestsTab from './privacyData/RequestsTab.svelte';
</script>

<div class="org-rights" data-testid="org-privacy-rights-panel">
  <ConsentTab scope="org" />
  <RequestsTab scope="org" />
</div>

<style>
  .org-rights {
    display: flex;
    flex-direction: column;
    gap: var(--settings-card-gap);
  }
</style>
