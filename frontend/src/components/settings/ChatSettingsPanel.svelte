<!--
  ChatSettingsPanel.svelte — one Settings entry for everything chat.

  Chat used to occupy two sidebar rows ("Chat" and "Chat & RAG"), which made the
  settings list longer and left users guessing which one held the knob they
  wanted. They are now tabs behind a single entry, ordered by who needs them:
  the per-user chat defaults first, platform tuning second and admin-only.

  The Advanced tab is not merely hidden for non-admins — it is never rendered,
  and the tab strip collapses to nothing, so a normal user sees a plain panel.
-->
<script lang="ts">
  import { t } from '$stores/app/locale';
  import Tabs, { type TabItem } from '$components/ui/Tabs.svelte';
  import ChatSettings from '$components/settings/ChatSettings.svelte';
  import ChatAdminSettings from '$components/settings/ChatAdminSettings.svelte';

  type ChatTabId = 'chat-general' | 'chat-advanced';

  /** Deep-link support: the settings search can target the advanced tab. */
  export let initialTab: ChatTabId = 'chat-general';
  export let isAdmin = false;

  // string, not the id union: <Tabs bind:activeId> is string-typed.
  let activeTab: string = initialTab;
  let seenInitial = initialTab;
  function followInitialTab(requested: typeof initialTab) {
    if (requested === seenInitial) return;
    seenInitial = requested;
    activeTab = requested;
  }
  $: followInitialTab(initialTab);

  // A non-admin can never sit on a tab that does not exist for them.
  $: if (!isAdmin && activeTab === 'chat-advanced') activeTab = 'chat-general';

  // Panels mount on first visit and stay mounted, hidden when inactive: the admin form holds
  // unsaved edits that an unmount on a tab switch would discard.
  const visited: Record<string, boolean> = {};
  $: if (activeTab) visited[activeTab] = true;

  $: tabs = [
    { id: 'chat-general', label: $t('chat.settings.tabs.general') },
    ...(isAdmin ? [{ id: 'chat-advanced', label: $t('chat.settings.tabs.advanced') }] : []),
  ] satisfies TabItem[];
</script>

<div class="chat-settings-panel" data-testid="chat-settings-panel">
  {#if tabs.length > 1}
    <Tabs sticky {tabs} bind:activeId={activeTab} ariaLabel={$t('chat.settings.title')} />
  {/if}

  <div
    id="tabpanel-chat-general"
    role={tabs.length > 1 ? 'tabpanel' : undefined}
    aria-labelledby={tabs.length > 1 ? 'tab-chat-general' : undefined}
    hidden={activeTab !== 'chat-general'}
  >
    {#if visited['chat-general']}
      <ChatSettings />
    {/if}
  </div>

  {#if isAdmin}
    <div
      id="tabpanel-chat-advanced"
      role="tabpanel"
      aria-labelledby="tab-chat-advanced"
      hidden={activeTab !== 'chat-advanced'}
    >
      {#if visited['chat-advanced']}
        <p class="tab-intro">{$t('chat.settings.tabs.advancedIntro')}</p>
        <ChatAdminSettings />
      {/if}
    </div>
  {/if}
</div>

<style>
  .chat-settings-panel {
    display: flex;
    flex-direction: column;
  }

  .tab-intro {
    margin: 0 0 var(--space-5);
    padding: var(--space-3) var(--space-3-5);
    border-inline-start: 3px solid var(--primary-color);
    border-radius: 0 var(--radius-md) var(--radius-md) 0;
    background-color: rgba(var(--primary-color-rgb), 0.08);
    font-size: var(--settings-help-size);
    line-height: var(--line-height-snug);
    color: var(--text-secondary);
  }
</style>
