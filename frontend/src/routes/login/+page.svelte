<script lang="ts">
  import '$styles/auth.css';
  import { resolve } from '$app/paths';
  import { goto, preloadCode } from '$app/navigation';
  import {
    login,
    getAuthMethods,
    loginWithPKI,
    accountLifecycle,
    sessionEndReason,
    type AuthMethods,
  } from '$stores/auth/auth';
  import { onMount, onDestroy } from 'svelte';
  import { get } from 'svelte/store';
  import { toastStore } from '$stores/toast';
  import { t } from '$stores/locale';
  import {
    loadPasswordPolicy,
    buildPasswordRequirements,
    FALLBACK_PASSWORD_POLICY,
    type PasswordPolicy,
  } from '$lib/auth/passwordPolicy';
  import { browser } from '$app/env';
  import { isCloudEdition } from '$lib/edition';
  import ClassificationBanner from '$components/auth/ClassificationBanner.svelte';
  import LoginBanner from '$components/auth/LoginBanner.svelte';
  import MfaEnrollment from '$components/mfa/MfaEnrollment.svelte';
  import AccountLifecyclePanel from '$components/auth/AccountLifecyclePanel.svelte';
  import EmailNotVerifiedPanel from '$components/auth/EmailNotVerifiedPanel.svelte';
  import MfaChallengeForm from '$components/auth/MfaChallengeForm.svelte';
  import LoginCredentialForm from '$components/auth/LoginCredentialForm.svelte';
  import ExternalSignInButtons from '$components/auth/ExternalSignInButtons.svelte';
  import LoginSuccessScreen from '$components/auth/LoginSuccessScreen.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import DemoSignIn from '$components/demo/DemoSignIn.svelte';
  import { createRetryCountdown } from '$lib/utils/retryAfter';
  import {
    isValidLoginIdentifier,
    loginFieldError,
    failureFocusField,
    SIGNED_IN_REDIRECT_DELAY_MS,
  } from '$lib/auth/loginIdentifier';
  import { startOidcLogin } from '$lib/auth/oidcLogin';
  import { runOidcCallback } from '$lib/auth/oidcCallback';
  import { createExternalSignIn } from '$lib/auth/externalSignIn';
  import { createLoginBanner } from '$lib/auth/loginBanner';

  // Cloud edition: the hosted sign-in component mounts into this node; an
  // auth-state listener hydrates our local user store once a session exists.
  let externalSignInNode: HTMLElement | null = null;
  let externalAuthLoading = isCloudEdition;
  const externalSignIn = createExternalSignIn({
    getNode: () => externalSignInNode,
    isSignedIn: () => loginSuccess,
    onSettled: () => {
      externalAuthLoading = false;
    },
    onSuccess: () => redirectHome(),
    onFailure: (message) => toastStore.error(message || $t('auth.loginFailed')),
  });

  // Import logo asset for proper Vite processing
  import logoBanner from '$assets/logo-banner.png';

  // Form data
  let email = '';
  let password = '';
  let loading = false;
  // A 429 carries Retry-After; hold the submit button for that long (#788).
  const retryCountdown = createRetryCountdown();
  const retryRemaining = retryCountdown.remaining;
  let oidcLoading = false;
  let pkiLoading = false;
  let formSubmitted = false;
  let loginSuccess = false;
  /** Show the "signing in" screen, then navigate home. */
  function redirectHome() {
    loginSuccess = true;
    setTimeout(() => void goto(resolve('/'), { replace: true }), SIGNED_IN_REDIRECT_DELAY_MS);
  }

  // MFA state. `mfaToken` is a short-lived half-token: memory only, never
  // localStorage/sessionStorage, and cleared on every exit from the MFA steps.
  let mfaRequired = false;
  let mfaEnrollmentRequired = false;
  let mfaToken = '';

  // Email verification (v377). `/auth/login` raises exactly ONE 403 — an
  // unverified address on a deployment that requires verification — so the HTTP
  // status identifies this state and no substring match on the localised
  // message is needed.
  let emailNotVerified = false;

  // Login banner (FedRAMP AC-8): consent is a server record, see $lib/auth/loginBanner.
  const banner = createLoginBanner();
  const {
    enabled: bannerEnabled,
    classification: bannerClassification,
    consentPending: bannerConsentPending,
    ackPending: bannerAckPending,
    ackError: bannerAckError,
  } = banner;

  // A banner hold means we are ALREADY signed in and the gate bounced us here,
  // so acknowledging must hit the API rather than merely dismiss the modal.
  $: bannerHold = $accountLifecycle?.code === 'banner_acknowledgment_required';
  // `banner_text_changed`: the user did consent — to different wording. Saying so
  // is the difference between "the notice was updated" and "this is broken".
  $: bannerNoticeUpdated = $accountLifecycle?.reason === 'banner_text_changed';
  // The banner hold has its own UI (the consent modal), so it must not fall
  // through to the account-lifecycle panels below — which would show an expired
  // account screen for a user whose account is perfectly fine.
  $: lifecyclePanel = $accountLifecycle && !bannerHold ? $accountLifecycle : null;

  // A hold can land after mount (the banner text changed under a live session), so re-arm the
  // modal rather than assuming onMount saw it. LoginBanner fetches the current wording from
  // /auth/banner regardless of what we hold here.
  $: if (bannerHold && !$bannerConsentPending) banner.armForHold();

  // Authentication methods
  let authMethods: AuthMethods = {
    methods: ['local'],
    oidc_enabled: false,
    pki_enabled: false,
    ldap_enabled: false,
    local_enabled: true,
    allow_registration: false,
    mfa_enabled: false,
    mfa_required: false,
    login_banner_enabled: false,
    demo_mode: false,
    login_banner_text: '',
    login_banner_classification: 'UNCLASSIFIED',
  };

  // False until `getAuthMethods()` has answered — success OR failure. The sign-in UI is gated
  // on it so the card is painted once, in its final shape, rather than corrected afterwards.
  //
  // It must also become true on FAILURE, and the `catch` below sets it: the defaults describe a
  // working local-only login, so a backend that cannot answer should still show the form. Gating
  // a login page on a request that can fail, with no fallback, is how a transient blip turns
  // into "nobody can sign in".
  let authMethodsLoaded = false;

  // The username/password form serves BOTH local accounts and LDAP — LDAP
  // credentials are posted to the same /auth/login endpoint — so it must not be
  // gated on `local_enabled` alone, or an LDAP-only deployment loses its only
  // way in.
  $: credentialFormEnabled = authMethods.local_enabled || authMethods.ldap_enabled;
  $: ssoButtonsEnabled = authMethods.oidc_enabled || authMethods.pki_enabled;

  // Validation
  let emailValid = true;
  let passwordValid = true;

  // Focus the email field on mount and fetch auth methods
  // Requirement bullets come from the server's active policy (nist / stig / custom), not a
  // hardcoded list: under nist there are no composition rules and the minimum is 15.
  let passwordPolicy: PasswordPolicy = FALLBACK_PASSWORD_POLICY;
  $: passwordRequirements = buildPasswordRequirements(passwordPolicy);
  onMount(() => {
    void loadPasswordPolicy().then((p) => (passwordPolicy = p));
  });

  onMount(() => {
    let handleVisibilityChange: (() => void) | undefined;
    let handlePageShow: (() => void) | undefined;

    void (async () => {
      // Reset loading states on mount (handles browser back button)
      oidcLoading = false;
      pkiLoading = false;
      loading = false;

      // Cloud edition: the hosted IdP owns login, registration, and MFA. Mount
      // its sign-in component and hydrate our store when it reports a session.
      // The community local-login / OIDC-callback flow below is skipped.
      if (isCloudEdition) {
        await externalSignIn.setup();
        return;
      }

      // Check for OIDC callback parameters
      const urlParams = new URLSearchParams(window.location.search);
      const code = urlParams.get('code');
      const state = urlParams.get('state');

      if (code && state) {
        // runOidcCallback never throws: an exception escaping here would pin the card to its
        // spinner (the auth-methods fetch below opens the gate), see $lib/auth/oidcCallback.
        const outcome = await runOidcCallback(code, state, (value) => {
          oidcLoading = value;
        });

        if (outcome.kind === 'redirect-home') {
          window.location.href = '/';
          return;
        }
        if (outcome.kind === 'success') {
          redirectHome();
          return;
        }
        // Only an IdP failure carries a message of its own.
        toastStore.error((outcome.kind === 'error' && outcome.message) || $t('auth.loginFailed'));
      }

      // Fetch available auth methods.
      //
      // Nothing that depends on the ANSWER is rendered until this resolves — see
      // `authMethodsLoaded` below. The defaults above describe a local-only deployment, so
      // rendering against them and then correcting inserts the SSO buttons, the PKI button,
      // the forgot-password row and the register link into an already-painted card. That is a
      // layout shift for a real user, and it made the whole auth E2E suite non-deterministic:
      // `wait_for_selector('#email')` returned on the pre-fetch paint, the fills succeeded, and
      // the click then raced the reflow. 58 auth tests failed that way on 2026-09-06 while the
      // same file passed 29/29 against an idle stack — the fetch is only slow enough to lose
      // when the machine is busy, which is precisely when the full gate runs.
      //
      // The `finally` is load-bearing, not defensive dressing: this onMount body has no
      // try/catch of its own, so before this the call could only reject as an unhandled
      // promise. With the UI gated on the flag, that would leave the card stuck on its
      // placeholder and make a transient backend blip indistinguishable from "sign-in is
      // down". Failing open to the local-only defaults is the safe direction for a login page.
      try {
        authMethods = await getAuthMethods();
      } catch (err) {
        console.error('Could not load auth methods; falling back to local sign-in', err);
      } finally {
        authMethodsLoaded = true;
      }

      // Banner settings come with the auth methods.
      banner.applyMethods(authMethods);

      const emailInput = document.getElementById('email');
      if (emailInput && !get(bannerConsentPending)) emailInput.focus();

      // Handle page visibility change (user returns via back button)
      handleVisibilityChange = () => {
        if (document.visibilityState === 'visible') {
          // Reset loading states when page becomes visible again
          oidcLoading = false;
          pkiLoading = false;
        }
      };

      handlePageShow = () => {
        oidcLoading = false;
        pkiLoading = false;
      };

      if (browser) {
        document.addEventListener('visibilitychange', handleVisibilityChange);
        // Also handle popstate (browser back/forward)
        window.addEventListener('pageshow', handlePageShow);
      }
    })();

    return () => {
      if (browser) {
        if (handleVisibilityChange) {
          document.removeEventListener('visibilitychange', handleVisibilityChange);
        }
        if (handlePageShow) {
          window.removeEventListener('pageshow', handlePageShow);
        }
      }
    };
  });

  // Tear down the hosted component + listener on unmount (cloud only).
  onDestroy(() => {
    retryCountdown.stop();
    externalSignIn.destroy();
  });

  // Check form validity
  function validateForm() {
    formSubmitted = true;
    emailValid = email.trim() !== '' && isValidLoginIdentifier(email);
    passwordValid = password.trim() !== '';

    return emailValid && passwordValid;
  }

  // A session exists now.
  async function handleLoginSuccess(result: Awaited<ReturnType<typeof login>>) {
    // The consent captured by the banner modal can finally be recorded. Ahead of the
    // forced-password-change branch below because the server checks the banner FIRST — clearing
    // the password hold without this one would just produce a banner 403 next.
    await banner.recordConsent();

    // The account carries `must_change_password`: the lifecycle gate refuses every route bar
    // PUT /users/me until it clears. Publishing the hold here shows the remedy immediately,
    // instead of the app shell failing its first request with a 403.
    if (result.must_change_password) {
      accountLifecycle.set({ code: 'password_change_required', message: '' });
      password = '';
      loading = false;
      return;
    }

    loading = false;
    redirectHome();
  }

  function handleLoginFailure(result: Awaited<ReturnType<typeof login>>) {
    console.error('Login.svelte: Login failed:', result.message);
    if (result.status === 429 || result.status === 503) retryCountdown.start(result.retry_after);
    toastStore.error(result.message || $t('auth.loginFailed'));

    // Steer focus from the HTTP status, never from the message text.
    const focusField = failureFocusField(result.status);
    if (focusField) document.getElementById(focusField)?.focus();
    // Clear password on failed authentication for security
    if (focusField === 'password') password = '';
  }

  // Handle form submission
  async function handleSubmit() {
    // Validate required fields first
    const fieldError = loginFieldError(email, password);
    if (fieldError) {
      toastStore.error($t(fieldError.messageKey));
      document.getElementById(fieldError.fieldId)?.focus();
      return;
    }

    if (!validateForm()) {
      return;
    }

    loading = true;

    // Fetch the gallery's route code while the credentials are verified, so the navigation
    // that follows a successful sign-in is not also a code download.
    void preloadCode('/').catch(() => {});

    try {
      // Call the login function from our auth store
      const result = await login(email.trim(), password);

      // Two different MFA challenges can come back here. Enrolment wins when
      // both flags are set: the account has no factor to verify yet, so the
      // TOTP prompt would have nothing to check against.
      if (result.mfa_required && result.mfa_token) {
        mfaToken = result.mfa_token;
        if (result.mfa_enrollment_required) {
          mfaEnrollmentRequired = true;
        } else {
          mfaRequired = true;
        }
        loading = false;
        return;
      }

      // The credentials were accepted but the address is unverified. Offer the
      // resend action instead of the generic "check your credentials" toast.
      if (!result.success && result.email_not_verified) {
        emailNotVerified = true;
        password = '';
        loading = false;
        return;
      }

      if (result.success) {
        await handleLoginSuccess(result);
      } else {
        handleLoginFailure(result);
      }
    } catch (err) {
      console.error('Login.svelte: Login error:', err);
      toastStore.error($t('auth.unexpectedError'));
    } finally {
      loading = false;
    }
  }

  /** Leave the unverified-address state and show the credential form again. */
  function dismissEmailNotVerified() {
    emailNotVerified = false;
    setTimeout(() => document.getElementById('password')?.focus(), 0);
  }

  // Handle OIDC login with timeout
  async function handleOIDCLogin() {
    oidcLoading = true;

    try {
      const result = await startOidcLogin();

      // If successful, the user is redirected to the identity provider
      // If failed, show error
      if (!result.success) {
        oidcLoading = false;
        toastStore.error(result.message || $t('auth.loginFailed'));
      }
      // Note: oidcLoading stays true during the redirect to the provider
    } catch (error) {
      oidcLoading = false;
      toastStore.error($t('auth.error.oidcUnreachable'));
    }
  }

  // Handle PKI login
  async function handlePKILogin() {
    pkiLoading = true;
    const result = await loginWithPKI();
    pkiLoading = false;

    if (result.success) {
      await banner.recordConsent();
      redirectHome();
    } else {
      toastStore.error(result.message || $t('auth.loginFailed'));
    }
  }

  // Public demo: the shared read-only account signed in without a password.
  async function handleDemoSignedIn() {
    await banner.recordConsent();
    redirectHome();
  }

  async function handleMFASuccess() {
    await banner.recordConsent();
    redirectHome();
  }

  // Cancel MFA and return to login
  function cancelMFA() {
    mfaRequired = false;
    mfaToken = '';
    password = '';
  }

  // Enrolment finished: /mfa/verify-setup already set the session cookies and
  // the store is hydrated, so proceed exactly as after a normal login. Calling
  // /auth/login again here would start a second challenge.
  async function handleEnrollmentComplete() {
    mfaEnrollmentRequired = false;
    mfaToken = '';
    password = '';
    await banner.recordConsent();
    redirectHome();
  }

  // Half-token spent/expired, or the user backed out — drop it and show the
  // credential form so they can mint a fresh one. The component owns the toast.
  function exitEnrollment() {
    mfaEnrollmentRequired = false;
    mfaToken = '';
    password = '';
    setTimeout(() => document.getElementById('password')?.focus(), 0);
  }

  async function handleBannerAcknowledge() {
    const outcome = await banner.acknowledge(bannerHold);
    if (outcome === 'signed-in') redirectHome();
    else if (outcome === 'dismissed')
      setTimeout(() => document.getElementById('email')?.focus(), 100);
  }

  function handleBannerDecline() {
    return banner.decline(() => {
      email = '';
      password = '';
      emailNotVerified = false;
      mfaRequired = false;
      mfaEnrollmentRequired = false;
      mfaToken = '';
    });
  }
</script>

<!-- Classification marking strip. The consent dialog is LoginBanner below, and only it:
     rendering a second consent modal here stacked two dialogs on the login page. -->
{#if $bannerEnabled}
  <ClassificationBanner classification={$bannerClassification} position="top" />
{/if}

<!-- Login Banner Modal (shows consent dialog before login) -->
{#if loginSuccess}
  <LoginSuccessScreen />
{:else}
  {#if $bannerConsentPending}
    <LoginBanner
      pending={$bannerAckPending}
      errorMessage={$bannerAckError}
      noticeUpdated={bannerNoticeUpdated}
      on:acknowledge={handleBannerAcknowledge}
      on:decline={handleBannerDecline}
    />
  {/if}

  <div class="auth-container" class:banner-offset={$bannerEnabled}>
    <div class="auth-card">
      <div class="auth-header">
        <div class="auth-logo">
          <img src={logoBanner} alt="OpenTranscribe" class="logo-banner" />
        </div>
        <!-- The lifecycle and unverified-address panels carry their own heading;
           "Sign in to your account" would misdescribe them. -->
        {#if !lifecyclePanel && !emailNotVerified}
          <h1>{$t('auth.login')}</h1>
          <p>{$t('auth.signInToAccount')}</p>
          {#if $sessionEndReason}
            <p class="session-ended-notice" role="status">
              {$sessionEndReason === 'absolute_timeout'
                ? $t('auth.sessionTimeout.endedAbsolute')
                : $t('auth.sessionTimeout.endedIdle')}
            </p>
          {/if}
        {/if}
      </div>
      {#if lifecyclePanel}
        <!-- `banner_acknowledgment_required` is handled by the consent modal above and is
           excluded from `lifecyclePanel`. -->
        <AccountLifecyclePanel
          code={lifecyclePanel.code}
          message={lifecyclePanel.message}
          {passwordRequirements}
          on:abandon={() => (password = '')}
        />
      {:else if isCloudEdition}
        <!-- Cloud edition: the hosted IdP owns login + registration + MFA. Its
           sign-in component mounts here; org context is resolved server-side
           from the IdP's org claim, and the IdP handles MFA factors itself. -->
        {#if externalAuthLoading}
          <div class="external-auth-loading">
            <Spinner size="small" />
            <p>{$t('auth.signingIn')}</p>
          </div>
        {/if}
        <div class="external-auth-mount" bind:this={externalSignInNode}></div>
      {:else if mfaEnrollmentRequired}
        <!-- Forced MFA enrolment: the deployment requires a second factor and this
         account has none, so login returned an enrolment half-token instead of
         a session. There is no way past this step. -->
        <MfaEnrollment
          {mfaToken}
          on:complete={handleEnrollmentComplete}
          on:expired={exitEnrollment}
          on:cancel={exitEnrollment}
        />
      {:else if mfaRequired}
        <MfaChallengeForm {mfaToken} on:success={handleMFASuccess} on:cancel={cancelMFA} />
      {:else if emailNotVerified}
        <EmailNotVerifiedPanel bind:email on:dismiss={dismissEmailNotVerified} />
      {:else if !authMethodsLoaded}
        <!-- Painted until /auth/methods answers. Everything below depends on which methods the
         deployment accepts, so rendering it against the defaults and correcting afterwards
         moves the submit button under the user's cursor (and under Playwright's click). -->
        <div class="auth-methods-loading" aria-live="polite" aria-busy="true">
          <Spinner size="small" />
          <p>{$t('auth.loadingSignInOptions')}</p>
        </div>
      {:else}
        <!-- Normal Login Form. Hidden entirely when neither local nor LDAP
         credentials are accepted: otherwise the user fills it in and the
         backend rejects every submission. -->
        {#if authMethods.demo_mode}
          <DemoSignIn disabled={loading} onSignedIn={handleDemoSignedIn} />
        {/if}
        {#if credentialFormEnabled}
          <LoginCredentialForm
            bind:email
            bind:password
            {loading}
            emailError={!emailValid && formSubmitted ? $t('auth.validIdentifierRequired') : ''}
            passwordError={!passwordValid && formSubmitted ? $t('auth.passwordRequired') : ''}
            showForgotPassword={authMethods.local_enabled}
            {retryRemaining}
            on:submit={handleSubmit}
          />
        {/if}

        {#if ssoButtonsEnabled}
          <ExternalSignInButtons
            oidcEnabled={authMethods.oidc_enabled}
            pkiEnabled={authMethods.pki_enabled}
            {oidcLoading}
            {pkiLoading}
            {loading}
            withDivider={credentialFormEnabled}
            on:oidc={handleOIDCLogin}
            on:pki={handlePKILogin}
          />
        {/if}

        {#if !credentialFormEnabled && !ssoButtonsEnabled}
          <p class="no-auth-methods" role="alert">{$t('auth.noAuthMethodsAvailable')}</p>
        {/if}

        <!-- Only advertise signup when the backend actually accepts it; otherwise
         the user fills the whole registration form and gets a 403. -->
        {#if authMethods.allow_registration}
          <div class="auth-links">
            <span class="auth-link-text">
              {$t('auth.needAccountPrefix')}
              <a href={resolve('/register')} class="auth-link">{$t('auth.register')}</a>
            </span>
          </div>
        {/if}
      {/if}
    </div>
  </div>
{/if}

<style>
  /* Cloud edition: hosted sign-in component mount target. */
  .external-auth-mount {
    display: flex;
    justify-content: center;
  }

  .external-auth-loading,
  .auth-methods-loading {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: var(--space-3);
    padding: var(--space-6) 0;
    color: var(--text-secondary);
    font-size: var(--font-size-body);
  }

  .auth-header p.session-ended-notice {
    margin-top: var(--space-3);
    padding: var(--space-2) var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    color: var(--text-color);
  }

  /* Shown when the deployment advertises no usable sign-in method at all. */
  .no-auth-methods {
    margin: 0;
    padding: var(--space-4);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background-color: var(--background-color);
    color: var(--text-secondary);
    font-size: var(--font-size-body);
    text-align: center;
  }

  /* inherits the card's text colour; the shared base would set --text-light */
  .auth-links {
    color: inherit;
  }

  .auth-link-text {
    color: var(--text-secondary);
    font-size: var(--font-size-body);
  }

  .auth-link {
    font-weight: var(--font-weight-medium);
  }

  .auth-logo .logo-banner {
    height: 60px;
    width: auto;
    object-fit: contain;
    border-radius: var(--radius-lg);
  }

  /* Banner offset for classification banner */
  .banner-offset {
    padding-top: var(--space-banner-offset-login);
  }
</style>
