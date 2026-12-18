<script lang="ts">
  import { t } from '$stores/app/locale';
  import { getServerVersion } from '$lib/api/version';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import { SLOT, splitAtSlot } from '$lib/i18n/slots';
  import { compareBuilds, normalizeCommit, sourceRefFor } from '$lib/utils/buildIdentity';
  import { CLIENT_BUILD } from '$lib/utils/clientBuild';

  export let showModal = false;

  // Compile-time constants (vite.config.ts `define`) — the identity of the bundle this
  // tab is actually running, which can lag the server after a deploy.
  const buildVersion = CLIENT_BUILD.version ?? '';
  const buildCommit = normalizeCommit(CLIENT_BUILD.commit);
  const buildTime = __BUILD_TIME__;
  const buildLabel = buildCommit ? `${buildVersion} (${buildCommit.sha})` : buildVersion;

  let serverVersion = '';
  /** The commit the running backend was built from, or 'unknown'. */
  let serverCommit = '';

  // Commit to commit when both sides know theirs, else release to release, else silent: a
  // `dev-<sha>` server can never equal a release semver, and a false "you are out of date"
  // is worse than no warning at all (issue #1273; rules in $lib/utils/buildIdentity).
  $: serverBuild = { version: serverVersion, commit: serverCommit };
  $: versionMismatch = compareBuilds(CLIENT_BUILD, serverBuild) === 'mismatch';

  // The licence and NOTICE links sit INSIDE one translated sentence each (issue #1222); the
  // translator places the {{license}} / {{notice}} placeholder, we render the link there.
  $: [licenseBefore, licenseAfter] = splitAtSlot(
    $t('about.legal.licensedUnder', { license: SLOT })
  );
  $: [noticeBefore, noticeAfter] = splitAtSlot($t('about.legal.thirdParty', { notice: SLOT }));

  function closeModal() {
    showModal = false;
  }

  async function fetchVersion() {
    try {
      // `/api/version` rather than `/health` (issue #862): a strict superset — the same
      // `version`, plus the `git_sha` the AGPL §13 source offer below has to resolve to.
      // An offer pointing at whatever `master` happens to be today is not an offer of
      // THIS version's Corresponding Source.
      const server = await getServerVersion();
      serverVersion = server.version;
      serverCommit = server.git_sha;
    } catch {
      serverVersion = '';
      serverCommit = '';
    }
  }

  /**
   * AGPL §13: a modified version made available to users over a network must prominently
   * offer those users its Corresponding Source. A link discharges that — but only if it
   * resolves to the code that is RUNNING, so it degrades explicitly rather than silently
   * pointing at the wrong tree:
   *
   *   real commit  -> /tree/<sha>              the exact Corresponding Source
   *   real version -> /releases/tag/vX.Y.Z     the released source
   *   neither      -> the repository root, and the modal SAYS the build could not
   *                   identify itself instead of implying the link is exact.
   *
   * ⚠️ This names the UPSTREAM repository. A downstream operator who MODIFIES
   * OpenTranscribe and serves it owes their users THEIR source, not ours. Making this
   * configurable is real remaining work; until it lands, `about.legal.sourceOfferModified`
   * says so in the UI rather than letting a modified deployment quietly offer code it is
   * not running.
   */
  const REPOSITORY_URL = 'https://github.com/attevon-llc/OpenTranscribe';

  $: sourceRef = sourceRefFor(serverBuild);
  $: sourceUrl =
    sourceRef.kind === 'commit'
      ? REPOSITORY_URL + '/tree/' + sourceRef.sha
      : sourceRef.kind === 'release'
        ? REPOSITORY_URL + '/releases/tag/' + sourceRef.tag
        : REPOSITORY_URL;
  $: sourceIsExact =
    sourceRef.kind === 'release' || (sourceRef.kind === 'commit' && sourceRef.exact);

  function ensureVersion(open: boolean) {
    if (open && !serverVersion) void fetchVersion();
  }

  $: ensureVersion(showModal);
</script>

<div class="about-modal-wrapper">
  <!-- `title` is the dialog's accessible name when the header slot replaces the visible one. -->
  <BaseModal
    isOpen={showModal}
    onClose={closeModal}
    size="xl"
    zIndex={1300}
    title={$t('about.title')}
  >
    <svelte:fragment slot="header">
      <div class="header-title-group">
        <h2 class="modal-title">{$t('about.title')}</h2>
        <div class="header-version">
          <span class="header-version-number" title={buildTime}>
            {$t('about.buildVersion')} <bdi dir="ltr">{buildLabel}</bdi>
          </span>
          {#if serverVersion}
            <span class="header-version-sep">&middot;</span>
            <span class="header-version-number" class:mismatch={versionMismatch}>
              {$t('about.serverVersion')} <bdi dir="ltr">{serverVersion}</bdi>
            </span>
          {/if}
          <span class="header-version-sep tagline-sep">&middot;</span>
          <span class="header-version-tagline">{$t('about.version')}</span>
        </div>
      </div>
    </svelte:fragment>

    <div class="about-content">
      {#if versionMismatch}
        <p class="version-mismatch" role="status">{$t('about.versionMismatch')}</p>
      {/if}

      <section class="intro-section">
        <p class="subtitle">{$t('about.subtitle')}</p>
        <p class="description">
          {$t('about.description')}
        </p>
      </section>

      <section class="features-section">
        <h3>{$t('about.keyFeatures')}</h3>
        <div class="features-grid">
          <div class="feature-item">
            <div class="feature-icon">
              <svg
                xmlns="http://www.w3.org/2000/svg"
                width="24"
                height="24"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
              >
                <circle cx="12" cy="12" r="10"></circle>
                <circle cx="12" cy="12" r="6"></circle>
                <circle cx="12" cy="12" r="2"></circle>
              </svg>
            </div>
            <div>
              <h4>{$t('about.aiTranscription')}</h4>
              <p>{$t('about.aiTranscriptionDesc')}</p>
            </div>
          </div>

          <div class="feature-item">
            <div class="feature-icon">
              <svg
                xmlns="http://www.w3.org/2000/svg"
                width="24"
                height="24"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
              >
                <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"></path>
                <circle cx="9" cy="7" r="4"></circle>
                <path d="M23 21v-2a4 4 0 0 0-3-3.87"></path>
                <path d="M16 3.13a4 4 0 0 1 0 7.75"></path>
              </svg>
            </div>
            <div>
              <h4>{$t('about.speakerDetection')}</h4>
              <p>{$t('about.speakerDetectionDesc')}</p>
            </div>
          </div>

          <div class="feature-item">
            <div class="feature-icon">
              <svg
                xmlns="http://www.w3.org/2000/svg"
                width="24"
                height="24"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
              >
                <circle cx="11" cy="11" r="8"></circle>
                <path d="m21 21-4.35-4.35"></path>
              </svg>
            </div>
            <div>
              <h4>{$t('about.fullTextSearch')}</h4>
              <p>{$t('about.fullTextSearchDesc')}</p>
            </div>
          </div>

          <div class="feature-item">
            <div class="feature-icon">
              <svg
                xmlns="http://www.w3.org/2000/svg"
                width="24"
                height="24"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
              >
                <path
                  d="M12 2a2 2 0 0 1 2 2c0 .74-.4 1.39-1 1.73V7h4a2 2 0 0 1 2 2v1.28c.6.35 1 .98 1 1.72 0 .74-.4 1.38-1 1.72V15a2 2 0 0 1-2 2h-4v1.27c.6.35 1 .98 1 1.73a2 2 0 1 1-4 0c0-.75.4-1.38 1-1.73V17H7a2 2 0 0 1-2-2v-1.28C4.4 13.38 4 12.74 4 12c0-.74.4-1.37 1-1.72V9a2 2 0 0 1 2-2h4V5.73C10.4 5.39 10 4.74 10 4a2 2 0 0 1 2-2z"
                ></path>
              </svg>
            </div>
            <div>
              <h4>{$t('about.llmSummaries')}</h4>
              <p>{$t('about.llmSummariesDesc')}</p>
            </div>
          </div>

          <div class="feature-item">
            <div class="feature-icon">
              <svg
                xmlns="http://www.w3.org/2000/svg"
                width="24"
                height="24"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
              >
                <rect x="2" y="3" width="20" height="14" rx="2" ry="2"></rect>
                <line x1="8" y1="21" x2="16" y2="21"></line>
                <line x1="12" y1="17" x2="12" y2="21"></line>
              </svg>
            </div>
            <div>
              <h4>{$t('about.progressiveWebApp')}</h4>
              <p>{$t('about.progressiveWebAppDesc')}</p>
            </div>
          </div>

          <div class="feature-item">
            <div class="feature-icon">
              <svg
                xmlns="http://www.w3.org/2000/svg"
                width="24"
                height="24"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
              >
                <rect x="3" y="11" width="18" height="11" rx="2" ry="2"></rect>
                <circle cx="12" cy="16" r="1"></circle>
                <path d="M7 11V7a5 5 0 0 1 10 0v4"></path>
              </svg>
            </div>
            <div>
              <h4>{$t('about.securePrivate')}</h4>
              <p>{$t('about.securePrivateDesc')}</p>
            </div>
          </div>
        </div>
      </section>

      <section class="workflow-section">
        <h3>{$t('about.howItWorks')}</h3>
        <div class="workflow-steps">
          <div class="step">
            <div class="step-number">1</div>
            <div class="step-content">
              <h4>{$t('about.stepUpload')}</h4>
              <p>{$t('about.stepUploadDesc')}</p>
            </div>
          </div>

          <div class="step">
            <div class="step-number">2</div>
            <div class="step-content">
              <h4>{$t('about.stepProcess')}</h4>
              <p>{$t('about.stepProcessDesc')}</p>
            </div>
          </div>

          <div class="step">
            <div class="step-number">3</div>
            <div class="step-content">
              <h4>{$t('about.stepEnhance')}</h4>
              <p>{$t('about.stepEnhanceDesc')}</p>
            </div>
          </div>

          <div class="step">
            <div class="step-number">4</div>
            <div class="step-content">
              <h4>{$t('about.stepExplore')}</h4>
              <p>{$t('about.stepExploreDesc')}</p>
            </div>
          </div>
        </div>
      </section>

      <section class="credits-section">
        <h3>{$t('about.builtWith')}</h3>
        <p class="credits-intro">{$t('about.builtWithIntro')}</p>

        <div class="credits-grid">
          <div class="credit-category">
            <h4>{$t('about.aiMachineLearning')}</h4>
            <div class="credit-links">
              <a
                href="https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.parakeet')}
              </a>
              <a
                href="https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.nemotron')}
              </a>
              <a
                href="https://github.com/avencera/scriptrs"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.scriptrs')}
              </a>
              <a
                href="https://huggingface.co/pyannote/speaker-diarization-community-1"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.pyannote')}
              </a>
              <a
                href="https://github.com/avencera/speakrs"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.speakrs')}
              </a>
              <a
                href="https://huggingface.co/prithivMLmods/Common-Voice-Gender-Detection"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.genderDetection')}
              </a>
            </div>
          </div>

          <div class="credit-category">
            <h4>{$t('about.backendInfrastructure')}</h4>
            <div class="credit-links">
              <a
                href="https://github.com/python/cpython"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.python')}
              </a>
              <a
                href="https://github.com/rust-lang/rust"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.rust')}
              </a>
              <a
                href="https://github.com/fastapi/fastapi"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.fastapi')}
              </a>
              <a
                href="https://github.com/postgres/postgres"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.postgresql')}
              </a>
            </div>
          </div>

          <div class="credit-category">
            <h4>{$t('about.frontend')}</h4>
            <div class="credit-links">
              <a
                href="https://github.com/sveltejs/svelte"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.svelte')}
              </a>
              <a
                href="https://github.com/microsoft/TypeScript"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.typescript')}
              </a>
            </div>
          </div>

          <div class="credit-category">
            <h4>{$t('about.queueTaskProcessing')}</h4>
            <div class="credit-links">
              <a
                href="https://github.com/celery/celery"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.celery')}
              </a>
              <a
                href="https://github.com/redis/redis"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.redis')}
              </a>
              <a
                href="https://github.com/mher/flower"
                target="_blank"
                rel="noopener noreferrer"
                class="credit-link"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path
                    d="M9 19c-5 1.5-5-2.5-7-3m14 6v-3.87a3.37 3.37 0 0 0-.94-2.61c3.14-.35 6.44-1.54 6.44-7A5.44 5.44 0 0 0 20 4.77 5.07 5.07 0 0 0 19.91 1S18.73.65 16 2.48a13.38 13.38 0 0 0-7 0C6.27.65 5.09 1 5.09 1A5.07 5.07 0 0 0 5 4.77a5.44 5.44 0 0 0-1.5 3.78c0 5.42 3.3 6.61 6.44 7A3.37 3.37 0 0 0 9 18.13V22"
                  ></path>
                </svg>
                {$t('about.credits.flower')}
              </a>
            </div>
          </div>
        </div>

        <p class="credits-footer">
          {$t('about.gratefulMessage')}
          <a
            href="https://github.com/openai/whisper"
            target="_blank"
            rel="noopener noreferrer"
            class="inline-link"
          >
            OpenAI Whisper
          </a>
          {$t('about.whisperFoundation')}
          <a
            href="https://huggingface.co/pyannote/speaker-diarization-community-1"
            target="_blank"
            rel="noopener noreferrer"
            class="inline-link"
          >
            pyannote/speaker-diarization-community-1
          </a>
          {$t('about.pyannoteFoundation')}
        </p>
      </section>

      <section class="legal-section">
        <h3>{$t('about.legal.title')}</h3>

        <p class="legal-line">
          {licenseBefore}<a
            href="{REPOSITORY_URL}/blob/master/LICENSE"
            target="_blank"
            rel="noopener noreferrer"
            class="inline-link"
          >
            {$t('about.legal.licenseName')}
          </a>{licenseAfter}
        </p>

        <p class="legal-line">
          {$t('about.legal.sourceOffer')}
          <a
            href={sourceUrl}
            target="_blank"
            rel="noopener noreferrer external"
            class="inline-link"
          >
            {sourceIsExact
              ? $t('about.legal.viewSourceExact')
              : $t('about.legal.viewSourceRepository')}
          </a>
          {#if !sourceIsExact}
            <span class="legal-caveat">{$t('about.legal.sourceOfferUnidentified')}</span>
          {/if}
        </p>

        <p class="legal-line">
          {noticeBefore}<a
            href="{REPOSITORY_URL}/blob/master/NOTICE"
            target="_blank"
            rel="noopener noreferrer"
            class="inline-link"
          >
            {$t('about.legal.noticeName')}
          </a>{noticeAfter}
        </p>

        <p class="legal-caveat">{$t('about.legal.sourceOfferModified')}</p>
      </section>
    </div>
  </BaseModal>
</div>

<style>
  .header-title-group {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .modal-title {
    margin: 0;
    font-size: var(--font-size-xl);
    color: var(--text-color);
  }

  .about-modal-wrapper :global(.modal-body) {
    padding: var(--space-8) !important;
  }

  .about-content {
    display: flex;
    flex-direction: column;
    gap: var(--space-8);
  }

  .subtitle {
    font-size: var(--font-size-xl);
    color: var(--primary-on-surface);
    font-weight: var(--font-weight-medium);
    margin: 0 0 var(--space-4) 0;
  }

  .description {
    color: var(--text-secondary);
    line-height: 1.6;
    margin: 0;
  }

  .features-section h3,
  .workflow-section h3 {
    color: var(--text-color);
    font-size: var(--font-size-xl);
    font-weight: var(--font-weight-semibold);
    margin: 0 0 var(--space-4) 0;
  }

  .features-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
    gap: var(--space-4);
  }

  .feature-item {
    display: flex;
    gap: var(--space-3);
    align-items: flex-start;
  }

  .feature-icon {
    font-size: var(--font-size-2xl);
    flex-shrink: 0;
  }

  .feature-item h4 {
    color: var(--text-color);
    font-size: var(--font-size-base);
    font-weight: var(--font-weight-semibold);
    margin: 0 0 var(--space-1) 0;
  }

  .feature-item p {
    color: var(--text-secondary);
    font-size: var(--font-size-md);
    line-height: 1.5;
    margin: 0;
  }

  .workflow-steps {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .step {
    display: flex;
    align-items: flex-start;
    gap: var(--space-4);
  }

  .step-number {
    flex-shrink: 0;
    width: 32px;
    height: 32px;
    background: var(--primary-color);
    color: var(--text-on-solid);
    border-radius: var(--radius-round);
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: var(--font-weight-semibold);
    font-size: var(--font-size-md);
  }

  .step-content h4 {
    color: var(--text-color);
    font-size: var(--font-size-base);
    font-weight: var(--font-weight-semibold);
    margin: 0 0 var(--space-1) 0;
  }

  .step-content p {
    color: var(--text-secondary);
    font-size: var(--font-size-md);
    line-height: 1.5;
    margin: 0;
  }

  .header-version {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    flex-wrap: wrap;
  }

  .header-version-number {
    color: var(--text-color);
    font-size: var(--font-size-body);
    font-weight: var(--font-weight-medium);
    white-space: nowrap;
  }

  .header-version-number.mismatch {
    color: var(--warning-text);
    font-weight: var(--font-weight-semibold);
  }

  .header-version-sep {
    color: var(--text-secondary);
    font-size: var(--font-size-body);
  }

  /* On a phone the tagline wraps; give it its own line so the separator
     before it is not left dangling at the end of the version row. */
  @media (max-width: 480px) {
    .tagline-sep {
      display: none;
    }

    .header-version-tagline {
      flex-basis: 100%;
    }
  }

  .version-mismatch {
    margin: 0;
    padding: var(--space-3) var(--space-4);
    border: 1px solid var(--warning-border);
    border-radius: var(--radius-md);
    background: var(--warning-bg);
    color: var(--warning-text);
    font-size: var(--font-size-body);
    line-height: 1.5;
  }

  .header-version-tagline {
    color: var(--text-secondary);
    font-size: var(--font-size-body);
  }

  /* Legal / license section (issue #862) */
  .legal-section h3 {
    color: var(--text-color);
    font-size: var(--font-size-xl);
    font-weight: var(--font-weight-semibold);
    margin: var(--space-8) 0 var(--space-4) 0;
  }

  .legal-line {
    color: var(--text-secondary);
    line-height: 1.6;
    margin: 0 0 var(--space-3) 0;
  }

  .legal-caveat {
    display: block;
    color: var(--text-secondary);
    font-size: var(--font-size-md);
    line-height: 1.5;
    margin: 0;
  }

  /* Credits Section Styles */
  .credits-section h3 {
    color: var(--text-color);
    font-size: var(--font-size-xl);
    font-weight: var(--font-weight-semibold);
    margin: 0 0 var(--space-4) 0;
  }

  .credits-intro {
    color: var(--text-secondary);
    line-height: 1.6;
    margin: 0 0 var(--space-6) 0;
  }

  .credits-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
    gap: var(--space-6);
    margin-bottom: var(--space-8);
  }

  .credit-category h4 {
    color: var(--text-color);
    font-size: var(--font-size-base);
    font-weight: var(--font-weight-semibold);
    margin: 0 0 var(--space-3) 0;
  }

  .credit-links {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .credit-link {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    color: var(--text-secondary);
    text-decoration: none;
    font-size: var(--font-size-body);
    line-height: 1.5;
    padding: var(--space-2) var(--space-3);
    border-radius: var(--radius-md);
    transition: all var(--duration-base) ease;
  }

  .credit-link:hover {
    color: var(--primary-on-surface);
    background: var(--hover-color);
    transform: translateX(4px);
  }

  :global([dir='rtl']) .credit-link:hover {
    transform: translateX(-4px);
  }

  .credit-link svg {
    flex-shrink: 0;
    opacity: 0.7;
  }

  .credit-link:hover svg {
    opacity: 1;
  }

  .credits-footer {
    color: var(--text-secondary);
    font-size: var(--font-size-body);
    line-height: 1.6;
    text-align: center;
    margin: 0;
  }

  .inline-link {
    color: var(--primary-on-surface);
    text-decoration: none;
    font-weight: var(--font-weight-medium);
  }

  .inline-link:hover {
    text-decoration: underline;
  }

  /* Mobile responsive */
  @media (max-width: 768px) {
    .about-modal-wrapper :global(.modal-body) {
      padding: var(--space-4) !important;
    }

    .about-content {
      gap: var(--space-5);
    }

    .features-grid {
      grid-template-columns: 1fr;
      gap: var(--space-3);
    }

    /* Keep steps as rows (number left, text right) — stacking them vertically
       wastes too much space on a small screen */
    .step {
      gap: var(--space-3);
    }

    .workflow-steps {
      gap: var(--space-3);
    }

    /* Credits responsive adjustments */
    .credits-grid {
      grid-template-columns: 1fr;
      gap: var(--space-4);
      margin-bottom: var(--space-4);
    }

    .credit-link {
      min-height: 44px;
    }
  }
</style>
