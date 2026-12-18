<script lang="ts">
  import { resolve } from '$app/paths';
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/app/locale';
  import type { Notification } from '$stores/websocket/websocket';
  import { iconFor, notificationTone, shortenFilename } from '$lib/notifications/display';
  import { formatRelativeTime } from '$lib/utils/formatting';
  import NotificationShell from './NotificationShell.svelte';
  import NotificationProgress from './NotificationProgress.svelte';

  /** A notification that is not part of a file's processing card (admin, sharing, ...). */
  export let notification: Notification;
  export let now: number;

  const dispatch = createEventDispatcher<{
    open: { ids: string[]; fileId: string };
    dismiss: { ids: string[] };
  }>();

  $: fileId = notification.data?.file_id;
  $: filename = notification.data?.filename;
  $: processing = notification.status === 'processing';
</script>

<NotificationShell
  icon={iconFor(notification.type)}
  tone={notificationTone(notification)}
  read={notification.read}
  {processing}
  dismissible={!!notification.dismissible}
  on:dismiss={() => dispatch('dismiss', { ids: [notification.id] })}
>
  <div class="notification-main">
    <h4 class="notification-title">{notification.title}</h4>
    <p
      class="notification-message"
      {...notification.type === 'monitoring_alert' ? { dir: 'ltr' } : {}}
    >
      {notification.message}
    </p>

    {#if notification.progress && processing}
      <NotificationProgress
        percent={notification.progress.percentage}
        label={notification.title}
        eta={notification.progress.etaDisplay ?? ''}
      />
    {/if}

    {#if fileId}
      <a
        href={resolve('/files/[id]', { id: fileId })}
        class="notification-action"
        on:click|preventDefault={() => dispatch('open', { ids: [notification.id], fileId })}
      >
        {typeof filename === 'string' && filename
          ? shortenFilename(filename)
          : $t('common.viewFile')}
      </a>
    {/if}
  </div>

  <div class="notification-meta">
    <span class="notification-time">{formatRelativeTime(notification.timestamp, now, $t)}</span>
  </div>
</NotificationShell>

<style>
  .notification-main {
    margin-bottom: var(--space-2);
  }

  .notification-title {
    margin: 0 0 var(--space-1) 0;
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
    line-height: 1.4;
  }

  .notification-message {
    margin: 0 0 var(--space-2) 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
    line-height: 1.4;
    overflow-wrap: anywhere;
  }

  .notification-action {
    display: block;
    margin-top: var(--space-2);
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-semibold);
    color: var(--primary-on-surface);
    text-decoration: none;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 100%;
    line-height: 1.2;
  }

  .notification-action:hover {
    text-decoration: underline;
  }

  .notification-time {
    font-size: var(--font-size-2xs);
    font-weight: var(--font-weight-medium);
    color: var(--text-secondary);
  }
</style>
