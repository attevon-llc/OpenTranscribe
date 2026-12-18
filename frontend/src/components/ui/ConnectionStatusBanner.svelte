<script lang="ts">
  /**
   * Slim, non-intrusive banner that surfaces real-time connection loss.
   *
   * The WebSocket store reconnects on its own (exponential backoff); this component only
   * *observes* {@link connectionStatus} and tells the user when live updates are paused so a
   * silent disconnect doesn't look like a frozen app. Hidden entirely while connected.
   */
  import { connectionStatus, websocketStore } from '$stores/websocket/websocket';
  import { t } from '$stores/app/locale';
  import { demoMode } from '$stores/demo/demo';

  $: status = $connectionStatus;
  // A first connect in flight is not a lost connection; saying "Reconnecting" there
  // flashed on every sign-in and page load.
  // The public demo has no live updates by design, so there is nothing to report as lost.
  $: visible = !$demoMode && (status === 'reconnecting' || status === 'disconnected');
  $: message =
    status === 'reconnecting'
      ? $t('connection.reconnecting')
      : $t('connection.disconnected');

  function retryNow() {
    websocketStore.connect();
  }
</script>

{#if visible}
  <div
    class="connection-banner"
    class:reconnecting={status === 'reconnecting'}
    role="status"
    aria-live="polite"
  >
    <span class="connection-dot" aria-hidden="true"></span>
    <span class="connection-message">{message}</span>
    {#if status === 'disconnected'}
      <button type="button" class="connection-retry" on:click={retryNow}>
        {$t('connection.retry')}
      </button>
    {/if}
  </div>
{/if}

<style>
  .connection-banner {
    position: fixed;
    bottom: 1rem;
    left: 50%;
    transform: translateX(-50%);
    z-index: var(--z-navbar);
    display: flex;
    align-items: center;
    gap: var(--space-2-5);
    max-width: calc(100vw - 2rem);
    padding: var(--space-2) var(--space-4);
    border-radius: var(--radius-pill);
    background: var(--surface-color);
    border: 1px solid var(--warning-color);
    box-shadow: var(--shadow-lg);
    color: var(--text-color);
    font-size: var(--font-size-md);
    line-height: 1.3;
  }

  .connection-dot {
    flex: 0 0 auto;
    width: 9px;
    height: 9px;
    border-radius: var(--radius-round);
    background: var(--warning-color);
  }

  /* Pulse only while actively reconnecting; steady when fully disconnected. */
  .connection-banner.reconnecting .connection-dot {
    animation: connection-pulse 1.4s ease-in-out infinite;
  }

  .connection-message {
    min-width: 0;
  }

  .connection-retry {
    flex: 0 0 auto;
    padding: var(--space-1) var(--space-3);
    border-radius: var(--radius-pill);
    border: 1px solid var(--border-color);
    background: var(--button-hover);
    color: var(--text-color);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-semibold);
    cursor: pointer;
    transition: background-color var(--duration-base) ease;
  }

  .connection-retry:hover {
    background: var(--border-color);
  }

  .connection-retry:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 2px;
  }

  @keyframes connection-pulse {
    0%,
    100% {
      opacity: 1;
    }
    50% {
      opacity: 0.4;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .connection-banner.reconnecting .connection-dot {
      animation: none;
    }
  }
</style>
