<script lang="ts">
  import { resolve } from '$app/paths';
  import { onMount, type Component } from 'svelte';
  import { goto, afterNavigate, preloadCode } from '$app/navigation';
  import { page } from '$app/state';
  import type { RouteId } from '$app/types';
  import { get } from 'svelte/store';

  // Import theme styles
  import '$styles/theme.css';
  import '$styles/form-elements.css';
  import '$styles/range-slider.css';
  import '$styles/tables.css';
  import '$styles/animations.css';
  import '$styles/search.css';
  import '$styles/settings-auth-panels.css';
  import '$styles/settings-ops-panels.css';
  import '$styles/settings-form-panels.css';
  import '$styles/settings-provider-panels.css';
  import '$styles/settings-shared.css';
  import '$styles/settings-token-panels.css';
  import '$styles/utilities.css';

  // Import auth store
  import {
    isAuthenticated,
    initAuth,
    authReady,
    getAuthMethods,
    accountLifecycle,
    installAccountLifecycleInterceptor,
    token,
    user,
  } from '$stores/auth/auth';
  import { capabilities, isCapabilityEnabled } from '$stores/app/capabilities';
  import { supportSession } from '$stores/supportAccess/supportSession';
  import { isCloudEdition } from '$lib/edition';
  import { startupRedirect } from '$lib/auth/startupRedirect';
  import { theme } from '$stores/app/theme';
  import { locale, localeReady, t } from '$stores/app/locale';
  import { llmStatusStore } from '$stores/app/llmStatus';
  import { networkStore } from '$stores/app/network';
  import { unregisterServiceWorkers } from '$lib/app/serviceWorkerCleanup';
  import { resetScrollLock } from '$lib/ui/scrollLock';
  import { initMonitoring } from '$lib/app/monitoring';
  import { initDownloadNotifications } from '$lib/services/downloadNotifications';
  import { runStartup } from '$lib/app/startup';
  import { settingsModalStore } from '$stores/settings/settingsModalStore';
  import {
    loadSettingsModal,
    loadSettingsModalShell,
    prefetchSettingsModal,
    whenIdle,
  } from '$lib/settings/settingsModalLoader';

  // Import components
  import Navbar from '$components/navbar/Navbar.svelte';
  import { demoMode, loadDemoAttributions } from '$stores/demo/demo';
  import NotificationsPanel from '$components/notifications/NotificationsPanel.svelte';
  import ToastContainer from '$components/ui/ToastContainer.svelte';
  import UploadManager from '$components/upload/UploadManager.svelte';
  import AppContent from '$components/app/AppContent.svelte';
  import ConnectionStatusBanner from '$components/ui/ConnectionStatusBanner.svelte';
  import SessionCheckScreen from '$components/auth/SessionCheckScreen.svelte';

  // Heavy, conditionally shown components are loaded with a dynamic import so every visitor
  // (the login page included) doesn't download them before first paint. Each one is fetched
  // the moment its condition is known, never on a click, so behaviour is unchanged.
  let SettingsModal: Awaited<ReturnType<typeof loadSettingsModal>>['default'] | null = null;
  // Painted while SettingsModal's chunk is still in flight, so the dialog opens at once and its
  // sidebar and content fill in afterwards. Small enough to be prefetched on idle (below).
  let SettingsModalShell: Awaited<ReturnType<typeof loadSettingsModalShell>>['default'] | null =
    null;
  let shellShown = false;
  let FirstRunWizard: typeof import('$components/settings/FirstRunWizard.svelte').default | null =
    null;
  let UsageReportPrompt:
    | typeof import('$components/settings/UsageReportPrompt.svelte').default
    | null = null;
  let ErasureRequestBanner:
    | typeof import('$components/privacy/ErasureRequestBanner.svelte').default
    | null = null;
  let VoiceprintUpgradeBanner:
    | typeof import('$components/speakers/VoiceprintUpgradeBanner.svelte').default
    | null = null;
  let DemoBanner: Component | null = null;
  let QuotaExceededModal:
    | typeof import('$lib/cloud/components/QuotaExceededModal.svelte').default
    | null = null;
  let LegalGateModal: typeof import('$lib/cloud/components/LegalGateModal.svelte').default | null =
    null;
  let IdleTimeoutDialog: typeof import('$components/auth/IdleTimeoutDialog.svelte').default | null =
    null;

  // The modal renders itself only while the store says open, and mounts already open, so a
  // deep link or event that opens settings before the chunk lands is not lost.
  function ensureSettingsModal(wanted: boolean) {
    if (!wanted || SettingsModal) return;
    void loadSettingsModal().then((m) => (SettingsModal = m.default));
    if (!SettingsModalShell)
      void loadSettingsModalShell().then((m) => (SettingsModalShell = m.default));
  }
  $: ensureSettingsModal($isAuthenticated && !lifecycleHold && $settingsModalStore.isOpen);

  // The real modal skips its enter animation when it takes over from the shell.
  function syncShellShown(
    open: boolean,
    shell: Component<never> | null,
    modal: Component<never> | null
  ) {
    if (!open) shellShown = false;
    else if (shell && !modal) shellShown = true;
  }
  $: syncShellShown($settingsModalStore.isOpen, SettingsModalShell, SettingsModal);

  // Warm the shell, the modal and the default section once the browser is idle after sign-in, so
  // the first open does not wait on the network. The user menu warms them again on hover/focus.
  let settingsPrefetchScheduled = false;
  function scheduleSettingsPrefetch(ready: boolean) {
    if (!ready || settingsPrefetchScheduled) return;
    settingsPrefetchScheduled = true;
    whenIdle(() => prefetchSettingsModal());
  }
  $: scheduleSettingsPrefetch($isAuthenticated && !lifecycleHold);
  // Warm the JS of every destination the navbar and the gallery lead to. SvelteKit's own
  // `data-sveltekit-preload-code="eager"` is not enough here: it scans the DOM once per
  // navigation, and the navbar only exists after auth resolves, so those links are missed until
  // the first click, which is the click that needs it. A click on Search/Chat/a file then finds
  // its route chunks already in the cache instead of fetching them (and their imports) in series.
  let routePrefetchScheduled = false;
  function scheduleRoutePrefetch(ready: boolean) {
    if (!ready || routePrefetchScheduled) return;
    routePrefetchScheduled = true;
    const routes: RouteId[] = ['/search', '/speakers', '/files/[id]', '/file-status'];
    if (isCapabilityEnabled($capabilities, 'chat.rag')) routes.push('/chat/[[conversationId]]');
    // A short timer, not `whenIdle`: a live page (websocket retries, thumbnails) rarely reports
    // idle before its 4 s timeout, and the first nav click usually lands sooner than that.
    setTimeout(() => {
      // One call per route: `preloadCode` takes a single route id (Kit 3), not a pathname.
      for (const route of routes) void preloadCode(route).catch(() => {});
    }, 600);
  }
  $: scheduleRoutePrefetch($isAuthenticated && !lifecycleHold && $capabilities.loaded);
  // The wizard only acts for the bootstrap super_admin (it checks completion on mount), and
  // Settings can only re-open it for that same role.
  function ensureFirstRunWizard(wanted: boolean) {
    if (!wanted || FirstRunWizard) return;
    void import('$components/settings/FirstRunWizard.svelte').then(
      (m) => (FirstRunWizard = m.default)
    );
  }
  $: ensureFirstRunWizard($isAuthenticated && !lifecycleHold && $user?.role === 'super_admin');
  // The first-login opt-in for the anonymous usage report (#1019) is for the super admin only.
  function ensureUsageReportPrompt(wanted: boolean) {
    if (!wanted || UsageReportPrompt) return;
    void import('$components/settings/UsageReportPrompt.svelte').then(
      (m) => (UsageReportPrompt = m.default)
    );
  }
  $: ensureUsageReportPrompt($isAuthenticated && !lifecycleHold && $user?.role === 'super_admin');
  // Lazy: only rendered during an active support-access session.
  let SupportAccessBanner:
    | typeof import('$components/supportAccess/SupportAccessBanner.svelte').default
    | null = null;
  function ensureSupportBanner(wanted: boolean) {
    if (!wanted || SupportAccessBanner) return;
    void import('$components/supportAccess/SupportAccessBanner.svelte').then(
      (m) => (SupportAccessBanner = m.default)
    );
  }
  $: ensureSupportBanner($supportSession.active);
  // Lazy: the banner only matters while an erasure request is open (self-service erasure, #1354).
  function ensureErasureBanner(wanted: boolean) {
    if (!wanted || ErasureRequestBanner) return;
    void import('$components/privacy/ErasureRequestBanner.svelte').then(
      (m) => (ErasureRequestBanner = m.default)
    );
  }
  $: ensureErasureBanner($isAuthenticated && !lifecycleHold);
  // Lazy: the voiceprint upgrade notice reads one small endpoint and renders nothing outside an upgrade.
  function ensureVoiceprintBanner(wanted: boolean) {
    if (!wanted || VoiceprintUpgradeBanner) return;
    void import('$components/speakers/VoiceprintUpgradeBanner.svelte').then(
      (m) => (VoiceprintUpgradeBanner = m.default)
    );
  }
  $: ensureVoiceprintBanner($isAuthenticated && !lifecycleHold);
  // Lazy: only a public demo deployment ever shows it (#628).
  function loadDemoBanner() {
    if (DemoBanner) return;
    void import('$components/demo/DemoBanner.svelte').then((m) => (DemoBanner = m.default));
  }
  $: if ($demoMode) loadDemoBanner();
  function ensureCloudModals(signedIn: boolean, externalToken: boolean) {
    // `__CLOUD_EDITION__` is a `define` literal, so Rollup drops this body (and the cloud chunks it
    // imports) from the community build; `isCloudEdition` is not folded across modules.
    if (!__CLOUD_EDITION__ || !signedIn) return;
    if (!QuotaExceededModal) {
      void import('$lib/cloud/components/QuotaExceededModal.svelte').then(
        (m) => (QuotaExceededModal = m.default)
      );
    }
    if (!LegalGateModal) {
      void import('$lib/cloud/components/LegalGateModal.svelte').then(
        (m) => (LegalGateModal = m.default)
      );
    }
    if (externalToken && !IdleTimeoutDialog) {
      void import('$components/auth/IdleTimeoutDialog.svelte').then(
        (m) => (IdleTimeoutDialog = m.default)
      );
    }
  }
  $: ensureCloudModals($isAuthenticated && !lifecycleHold, $token === 'external');

  /**
   * Routes reachable without a session — the ONE definition.
   *
   * This list previously existed twice (an imperative copy in the onMount guard
   * and a `{@const}` copy in the template). They drifted independently, which
   * meant a route could be guarded as public and still render the "redirect in
   * flight" loading screen forever. Add new public routes here only.
   *
   * `/accept-invite` and `/verify-email` are unauthenticated by definition: the
   * account either does not exist yet or cannot sign in until it is verified.
   *
   * Cloud edition: the hosted IdP owns login, sign-up and recovery inline on
   * /login, so the local credential routes are dead there and are redirected.
   */
  const TOKEN_PUBLIC_PATHS = ['/accept-invite', '/verify-email'];
  const LOCAL_CREDENTIAL_PATHS = ['/register', '/forgot-password', '/reset-password'];
  const PUBLIC_PATHS = isCloudEdition
    ? ['/login', ...TOKEN_PUBLIC_PATHS]
    : ['/login', ...LOCAL_CREDENTIAL_PATHS, ...TOKEN_PUBLIC_PATHS];

  // A lifecycle hold (`must_change_password` / expired account) confines the
  // session to the login route, which renders the remedy. See $stores/auth/auth.
  $: lifecycleHold = $accountLifecycle !== null;

  // The onMount auth guard below only reaches its `if (isAuth) { llmStatusStore.initialize() }`
  // branch on a page LOAD/refresh where a session cookie already exists. A client-side login
  // (no full page reload — the normal path through /login) never re-runs onMount, so nothing
  // ever calls it: Chat and every other isLLMAvailable-gated surface stays stuck on
  // "unavailable" until the user manually refreshes the tab. Watching the reactive store instead
  // covers every sign-in path (password, OIDC, PKI, MFA verify, ...) with one definition;
  // initialize() itself deduplicates concurrent/repeat calls, so this is safe to also fire
  // alongside the onMount call on a fresh page load.
  $: if ($isAuthenticated) {
    void llmStatusStore.initialize();
  }

  // A support-access session lives in this tab's sessionStorage (issue #1122). Re-validate it
  // once the session and the tenancy mode are both known; it clears silently if the grant
  // is no longer active or the deployment is not multi-tenant.
  let supportRestoreTried = false;
  function restoreSupportSession(ready: boolean) {
    if (!ready || supportRestoreTried) return;
    supportRestoreTried = true;
    void supportSession.restore();
  }
  $: restoreSupportSession($isAuthenticated && $capabilities.loaded);

  // Classification banner state
  let bannerEnabled = false;
  let bannerClassification:
    | 'UNCLASSIFIED'
    | 'CUI'
    | 'FOUO'
    | 'CONFIDENTIAL'
    | 'SECRET'
    | 'TOP SECRET'
    | 'TOP SECRET//SCI' = 'UNCLASSIFIED';
  // Needed only on deployments that enable the banner, so it is fetched when that is known
  // rather than shipped to every visitor with the layout.
  let ClassificationBanner:
    | typeof import('$components/auth/ClassificationBanner.svelte').default
    | null = null;
  function ensureClassificationBanner(wanted: boolean) {
    if (!wanted || ClassificationBanner) return;
    void import('$components/auth/ClassificationBanner.svelte').then(
      (m) => (ClassificationBanner = m.default)
    );
  }
  $: ensureClassificationBanner(bannerEnabled && $isAuthenticated);

  /**
   * Handle bfcache (back-forward cache) restoration.
   *
   * When a user logs out and then clicks the back button, browsers may restore
   * the previous page from an in-memory snapshot (bfcache) — bypassing all our
   * store clearing, route guards, and auth checks because the DOM is served
   * from the cached snapshot. This can leak User A's data to User B on shared
   * devices, or briefly flash protected content to logged-out users.
   *
   * The `pageshow` event's `persisted` flag is true when the page was restored
   * from bfcache. When that happens, we force a fresh navigation to re-run the
   * auth check pipeline (initAuth → goto).
   */
  function handlePageShow(event: PageTransitionEvent) {
    if (!event.persisted) return;
    // Page was restored from bfcache — force a hard reload of the current URL
    // so the layout's auth guard re-evaluates with fresh state. Using
    // window.location.reload() bypasses the SPA router entirely, guaranteeing
    // that stale stores/DOM are discarded.
    window.location.reload();
  }

  // Initialize auth state when the component mounts
  onMount(() => {
    window.addEventListener('pageshow', handlePageShow);

    // Observe the two account-lifecycle 403s (object `detail`) on every request.
    installAccountLifecycleInterceptor();

    // Optional, env-gated error reporting — no-op unless VITE_SENTRY_DSN is set.
    initMonitoring();

    // The app ships no service worker — shed any left over from an older build
    // (and the caches it created) so nobody is pinned to a stale bundle.
    void unregisterServiceWorkers();

    // Initialize theme
    document.documentElement.setAttribute('data-theme', get(theme));

    // Async initialization — use IIFE so we can still return a sync cleanup
    void (async () => {
      // Initialize network connectivity monitoring
      networkStore.initialize();

      // Edition capabilities are loaded by initAuth() once it knows there is a session (and by
      // each login path for the new user) — a parallel fetch here duplicated both.

      // Locale, auth methods (banner settings) and the session check are independent, so
      // they run concurrently instead of as three serial round trips.
      const { authMethods, authFailed, authError } = await runStartup({
        initLocale: () => locale.initialize(),
        getAuthMethods,
        initAuth,
      });

      // Bridges downloadStore transitions into the persistent bell (#569). Needs the
      // locale initialised first so its notification copy isn't built pre-translation.
      initDownloadNotifications();

      if (authMethods?.login_banner_enabled) {
        bannerEnabled = true;
        bannerClassification =
          (authMethods.login_banner_classification as typeof bannerClassification) ||
          'UNCLASSIFIED';
      }

      try {
        if (authFailed) throw authError;

        const isAuth = get(isAuthenticated);
        const currentPath = page.url.pathname;

        // Cloud edition: the hosted IdP owns login/registration/forgot-password, so the local
        // credential routes are dead there (see $lib/auth/startupRedirect).
        const redirectTo = startupRedirect({
          isAuthenticated: isAuth,
          path: currentPath,
          isCloudEdition,
          publicPaths: PUBLIC_PATHS,
          localCredentialPaths: LOCAL_CREDENTIAL_PATHS,
        });
        if (redirectTo === '/login') void goto(resolve('/login'), { replace: true });
        else if (redirectTo === '/') void goto(resolve('/'), { replace: true });

        // Initialize LLM status store after authentication is ready
        if (isAuth) {
          try {
            await llmStatusStore.initialize();
          } catch (error) {
            console.warn('[Layout] Failed to initialize LLM status store:', error);
          }
        }
      } catch (error) {
        console.error('Layout: onMount - Error during initAuth or subsequent logic:', error);
        const currentPath = page.url.pathname;
        if (currentPath !== '/login' && currentPath !== '/register') {
          void goto(resolve('/login'), { replace: true });
        }
      }
    })();

    return () => {
      window.removeEventListener('pageshow', handlePageShow);
    };
  });

  // Public demo: credit for the seeded files is loaded once a visitor has a session.
  $: if ($demoMode && $isAuthenticated) void loadDemoAttributions();

  // Guarantee no stuck overflow:hidden after any client-side navigation
  afterNavigate(() => {
    resetScrollLock();
  });

  // A lifecycle hold can land on any page (an admin can force a password change
  // mid-session). Bounce to /login, which owns both remedy screens. `goto` keeps
  // this an SPA navigation — a full reload would drop the in-memory reason.
  $: if ($authReady && lifecycleHold && page.url.pathname !== '/login') {
    void goto(resolve('/login'), { replace: true });
  }
</script>

<!-- Locale and auth start concurrently (runStartup), so wait for both: rendering on
     auth alone painted the shell against an uninitialised i18next (raw nav keys). -->
{#if $authReady && $localeReady}
  <!-- PUBLIC_PATHS is defined once, in the script block, and shared with the
       imperative guard above. Do not reintroduce a second copy here. -->
  {@const isPublicPath = PUBLIC_PATHS.includes(page.url.pathname)}

  <!-- Classification Banner (FedRAMP AC-8) - shows on all pages when enabled -->
  {#if bannerEnabled && $isAuthenticated && ClassificationBanner}
    <svelte:component
      this={ClassificationBanner}
      classification={bannerClassification}
      position="top"
    />
  {/if}

  <div
    class="app"
    class:has-banner={bannerEnabled && $isAuthenticated}
    class:has-support-banner={$supportSession.active}
    style="--banner-offset: {bannerEnabled && $isAuthenticated ? '28px' : '0px'}"
  >
    <!-- First focusable element in the app. Visually hidden until :focus-visible so it
         doesn't disturb sighted layout, but never display:none/visibility:hidden — that
         would remove it from the focus order and defeat the point (issue #785). -->
    <a href="#main-content" class="skip-link">{$t('a11y.skipToContent')}</a>
    <ToastContainer />
    {#if $isAuthenticated && !lifecycleHold}
      <Navbar />
      {#if $supportSession.active && SupportAccessBanner}<svelte:component
          this={SupportAccessBanner}
        />{/if}
      {#if $demoMode && DemoBanner}<svelte:component this={DemoBanner} />{/if}
      {#if ErasureRequestBanner}<svelte:component this={ErasureRequestBanner} />{/if}
      {#if VoiceprintUpgradeBanner}<svelte:component this={VoiceprintUpgradeBanner} />{/if}
      {#if UsageReportPrompt}<svelte:component this={UsageReportPrompt} />{/if}
      <NotificationsPanel />
      <UploadManager />
      {#if SettingsModal}
        <svelte:component this={SettingsModal} skipEnter={shellShown} />
      {:else if SettingsModalShell && $settingsModalStore.isOpen}
        <svelte:component this={SettingsModalShell} />
      {/if}
      {#if FirstRunWizard}<svelte:component this={FirstRunWizard} />{/if}
      <ConnectionStatusBanner />
      {#if isCloudEdition}
        {#if QuotaExceededModal}<svelte:component this={QuotaExceededModal} />{/if}
        {#if LegalGateModal}<svelte:component this={LegalGateModal} />{/if}
        <!-- Idle/absolute timeout for sessions held by an external identity
             provider (#1106). Built-in sessions are timed out server-side. -->
        {#if $token === 'external' && IdleTimeoutDialog}
          <svelte:component this={IdleTimeoutDialog} />
        {/if}
      {/if}
    {/if}

    {#if lifecycleHold && isPublicPath}
      <!-- Account-lifecycle hold: the session (if any) can reach nothing but the
           remedy, so render /login bare — chrome would only offer dead links.
           `password_change_required` keeps the session; `account_expired` has
           already torn it down. -->
      <main id="main-content" tabindex="-1" class="content no-navbar">
        <slot />
      </main>
    {:else if $isAuthenticated && !isPublicPath && !$supportSession.restoring}
      <!-- Authenticated user on a protected route — render the app -->
      <!-- A support session switches which tenant the same login reads. Keying on the grant
           remounts the page on both edges, so nothing rendered under one scope survives into
           the other (a same-route goto would not refetch). -->
      {#key $supportSession.grantUuid}
        <AppContent>
          <slot />
        </AppContent>
      {/key}
    {:else if !$isAuthenticated && isPublicPath}
      <!-- Unauthenticated user on a public page (login/register/forgot-password) — render it -->
      <main id="main-content" tabindex="-1" class="content no-navbar">
        <slot />
      </main>
    {:else}
      <!--
        Route mismatch — either:
        - Authenticated user on a public page (will redirect to /) OR
        - Unauthenticated user on a protected page (will redirect to /login)
        Show loading screen while the redirect is in flight to prevent
        Flash of Authenticated Content (FOAC) / protected content leakage.
      -->
      <SessionCheckScreen />
    {/if}
  </div>
{:else}
  <!-- Initial auth verification still in progress. A protected route gets the app frame as a
       skeleton (no account data, none of the real app's selectors); /login gets the brand mark.
       The real app and the login form still render only once authReady, so nothing
       authenticated can reach a logged-out visitor. -->
  <SessionCheckScreen shell={!PUBLIC_PATHS.includes(page.url.pathname)} />
{/if}

<style>
  .app {
    display: flex;
    flex-direction: column;
    min-height: 100vh;
    min-height: 100dvh;
  }

  /* Clipped off-screen rather than display:none/visibility:hidden, which would remove it
     from the focus order and defeat the point (issue #785). Revealed on :focus-visible. */
  .skip-link {
    position: absolute;
    top: -9999px;
    inset-inline-start: 0;
    width: 1px;
    height: 1px;
    overflow: hidden;
    padding: 0;
    background: var(--primary-color);
    color: var(--text-on-solid);
    z-index: var(--z-critical);
  }

  .skip-link:focus-visible {
    top: 0.5rem;
    inset-inline-start: 0.5rem;
    width: auto;
    height: auto;
    padding: var(--space-2) var(--space-4);
    border-radius: var(--radius-sm);
    font-weight: var(--font-weight-semibold);
    text-decoration: none;
  }

  /* Offset for classification banner (approx 28px) */
  .app.has-banner {
    padding-top: 28px;
  }

  /* A support-access banner sits fixed under the navbar; its measured height (it wraps on narrow
     screens) is published as --support-banner-height, and every page that sizes itself from
     --content-top follows. */
  .app.has-support-banner {
    --content-top: calc(
      var(--navbar-height) + env(safe-area-inset-top, 0px) + var(--support-banner-height) +
        var(--demo-banner-height) + var(--erasure-banner-height, 0px) +
        var(--voiceprint-banner-height)
    );
  }

  /* The erasure notice is fixed under the navbar too (and under a support banner when both show). */
  .app:not(.has-support-banner) {
    --content-top: calc(
      var(--navbar-height) + env(safe-area-inset-top, 0px) + var(--demo-banner-height) +
        var(--erasure-banner-height, 0px) + var(--voiceprint-banner-height)
    );
  }

  /* Push navbar down when banner is present */
  :global(.app.has-banner .navbar) {
    top: 28px !important;
  }

  .content {
    flex: 1;
    /* Exposed as a variable so a full-bleed page (chat) can cancel it with a
       negative margin instead of hardcoding — and stay correct across the
       breakpoint below. */
    --content-padding: 1rem;
    padding: var(--content-padding);
    margin-top: var(--content-top);
  }

  .content.no-navbar {
    margin-top: 0;
  }

  @media (min-width: 768px) {
    .content {
      --content-padding: 2rem;
    }
  }
</style>
