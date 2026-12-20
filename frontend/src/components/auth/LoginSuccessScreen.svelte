<script lang="ts">
  import { t } from '$stores/locale';
  import Spinner from '$components/ui/Spinner.svelte';
</script>

<!-- Full-page login success transition -->
<div class="login-success-fullpage">
  <img src="/icons/icon-192x192.png" class="login-success-logo" alt="" />
  <Spinner size="small" />
  <p class="login-success-text">{$t('auth.signingIn')}</p>
</div>

<style>
  .login-success-fullpage {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: var(--space-5);
    min-height: 100vh;
    min-height: 100dvh;
    background: var(--bg-primary);
  }

  .login-success-logo {
    width: 64px;
    height: 64px;
    border-radius: var(--radius-2xl);
    animation: login-success-pulse 1.5s ease-in-out infinite;
  }

  .login-success-text {
    color: var(--text-secondary);
    font-size: var(--font-size-ui);
    font-weight: var(--font-weight-medium);
    margin: 0;
  }

  @keyframes login-success-pulse {
    0%,
    100% {
      opacity: 1;
      transform: scale(1);
    }
    50% {
      opacity: 0.7;
      transform: scale(0.97);
    }
  }
</style>
