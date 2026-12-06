<!--
  LiveSessionView.svelte — the orchestrator of the live page (plan 3).

  Reads `liveSession` and renders the phase: setup, the running session (status bar,
  transcript, speaker rail), or the end card. It owns the follow controller,
  turns store state into blocks once per animation frame, and guards leaving the page while a
  session is recording. All session work is in `$lib/live/sessionController`.
-->
<script lang="ts">
  import { onDestroy } from 'svelte';
  import { beforeNavigate, goto } from '$app/navigation';
  import { resolve } from '$app/paths';
  import { t } from '$stores/locale';
  import { translateSpeakerLabel } from '$lib/i18n';
  import Banner from '$components/ui/Banner.svelte';
  import ConfirmationModal from '$components/ConfirmationModal.svelte';
  import LiveEndCard from '$components/live/LiveEndCard.svelte';
  import LiveNotice from '$components/live/LiveNotice.svelte';
  import LiveRecoverDialog from '$components/live/LiveRecoverDialog.svelte';
  import LiveSetupCard from '$components/live/LiveSetupCard.svelte';
  import LiveSpeakerRail from '$components/live/LiveSpeakerRail.svelte';
  import LiveStatusBar from '$components/live/LiveStatusBar.svelte';
  import LiveTranscript from '$components/live/LiveTranscript.svelte';
  import { LiveApi } from '$lib/api/live';
  import { listProfiles } from '$lib/api/speakerClusters';
  import { downloadBackup } from '$lib/live/backupDownload';
  import {
    confirmSpeaker,
    dismissSpeakerSuggestion,
    resetLive,
    startLive,
    stopLive,
    type StartLiveRequest,
  } from '$lib/live/sessionController';
  import { describeSpeaker, speakingNow, talkTimes, type SpeakerDisplay } from '$lib/live/speakerDisplay';
  import { failureCopy } from '$lib/live/failureCopy';
  import { buildTurnBlocks, type TurnBlock } from '$lib/live/turnBlocks';
  import type { FollowScroll } from '$lib/transcriptCore/followScroll';
  import { dispatchLive, liveSession } from '$stores/liveSession';

  const RUNNING = ['connecting', 'live', 'recording_only', 'ending'];
  const NO_SPACE_LANGUAGES = new Set(['ja', 'zh', 'ko', 'th']);

  let follow: FollowScroll | null = null;
  let following = true;
  let lastRequest: StartLiveRequest | null = null;
  let blocks: TurnBlock[] = [];
  let frameHandle = 0;
  let names = new Map<string, string>();
  let namesRequested = false;
  let leaving: { url: URL } | null = null;
  let uploading = false;
  let uploadFailed = false;
  let refineTimer: ReturnType<typeof setInterval> | null = null;

  $: state = $liveSession;
  $: phase = state.phase;
  $: running = RUNNING.includes(phase);
  $: afterSession = state.ready?.captions === 'after_session' || state.session?.captions === 'after_session';
  $: joiner = NO_SPACE_LANGUAGES.has(lastRequest?.language ?? '') ? '' : ' ';
  $: chips = Object.values(state.transcript.speakers);
  $: displays = new Map<number, SpeakerDisplay>(
    chips.map((chip) => [chip.speaker, describeSpeaker(chip, names, generic(chip.speaker))])
  );
  $: speaking = speakingNow(state.transcript, state.transcript.lastSeq > 0 ? latestT() : 0);
  $: talk = talkTimes(state.transcript.turns);
  $: failure = state.failure;
  $: showRecover = phase === 'error' && failure !== null && failureCopy(failure).offersBackup;
  $: if (!namesRequested && chips.some((c) => c.identity || c.suggestion)) void loadNames();
  // Rebuild the blocks at most once per animation frame, however many events arrived.
  $: scheduleBlocks(state);

  const generic = (speaker: number) => translateSpeakerLabel(`SPEAKER_${speaker}`);

  function latestT(): number {
    return state.transcript.utterances.at(-1)?.committed.at(-1)?.end ?? 0;
  }

  function scheduleBlocks(current: typeof state) {
    if (frameHandle || typeof requestAnimationFrame === 'undefined') return;
    frameHandle = requestAnimationFrame(() => {
      frameHandle = 0;
      blocks = buildTurnBlocks(current.transcript, blocks, latestT(), joiner);
    });
  }

  async function loadNames() {
    namesRequested = true;
    try {
      names = new Map((await listProfiles()).map((p) => [p.uuid, p.name]));
    } catch {
      names = new Map();
    }
  }

  function begin(event: CustomEvent<StartLiveRequest>) {
    lastRequest = event.detail;
    blocks = [];
    namesRequested = false;
    void startLive(event.detail);
  }

  function retry() {
    if (!lastRequest) return void resetLive();
    blocks = [];
    void startLive(lastRequest);
  }

  async function recordOnly() {
    await resetLive();
    await goto(resolve('/'));
    window.dispatchEvent(new CustomEvent('openAddMediaModal', { detail: { activeTab: 'record' } }));
  }

  async function uploadBackup() {
    if (!state.session || !state.backup) return;
    uploading = true;
    uploadFailed = false;
    try {
      const { file_uuid } = await LiveApi.recoverSession(state.session.session_uuid, state.backup);
      await resetLive();
      await goto(resolve('/files/[id]', { id: file_uuid }));
    } catch {
      uploadFailed = true;
    } finally {
      uploading = false;
    }
  }

  function saveBackup() {
    if (state.backup) downloadBackup(state.backup, 'live-session-backup.webm');
  }

  function toggleFollow() {
    if (following) follow?.pause();
    else follow?.resume();
  }

  function openFile(event: CustomEvent<string>) {
    void goto(resolve('/files/[id]', { id: event.detail }));
  }

  async function leaveConfirmed() {
    const target = leaving?.url;
    leaving = null;
    await stopLive();
    await resetLive();
    // `target` is the URL SvelteKit gave to beforeNavigate: already resolved, base path included.
    // eslint-disable-next-line svelte/no-navigation-without-resolve -- see above
    if (target) void goto(target);
  }

  beforeNavigate(({ cancel, to }) => {
    if (running && to) {
      cancel();
      leaving = { url: to.url };
    }
  });

  function onBeforeUnload(event: BeforeUnloadEvent) {
    if (running) event.preventDefault();
  }

  // After Stop the batch pass refines the transcript; mark it done when the file completes.
  $: if (phase === 'refining' && state.ended && refineTimer === null) {
    const uuid = state.ended.fileUuid;
    refineTimer = setInterval(async () => {
      try {
        if ((await LiveApi.fileStatus(uuid)) === 'completed') dispatchLive({ type: 'refined' });
      } catch {
        // The next tick asks again.
      }
    }, 5000);
  } else if (phase !== 'refining' && refineTimer !== null) {
    clearInterval(refineTimer);
    refineTimer = null;
  }

  onDestroy(() => {
    if (frameHandle) cancelAnimationFrame(frameHandle);
    if (refineTimer !== null) clearInterval(refineTimer);
    void resetLive();
  });
</script>

<svelte:window on:beforeunload={onBeforeUnload} />

<div class="view" data-testid="live-session-view" data-phase={phase}>
  {#if phase === 'idle' || phase === 'requesting' || (phase === 'error' && !showRecover)}
    <div class="setup-wrap">
      {#if phase === 'error' && failure}
        <LiveNotice {failure} on:retry={retry} on:recordonly={recordOnly} />
      {/if}
      <LiveSetupCard starting={phase === 'requesting'} on:start={begin} />
    </div>
  {:else}
    {#if running}
      <LiveStatusBar
        {phase}
        engine={state.ready?.engine ?? null}
        latencyClass={state.ready?.latency_class ?? null}
        {afterSession}
        level={state.level}
        maxSeconds={state.session?.max_duration_s ?? 0}
        {following}
        on:stop={() => void stopLive()}
        on:togglefollow={toggleFollow}
      />
    {/if}

    {#if running && state.transcript.outOfSync}
      <Banner tone="warning" testid="live-out-of-sync">{$t('live.outOfSync')}</Banner>
    {/if}

    {#if phase === 'recording_only'}
      <Banner tone="warning" testid="live-recording-only">{$t('live.recordingOnly')}</Banner>
    {/if}

    {#if phase === 'refining' || phase === 'ended'}
      <LiveEndCard
        phase={phase}
        durationS={state.ended?.durationS || latestT()}
        speakerCount={chips.length}
        firstLine={blocks[0]?.committed ?? ''}
        fileUuid={state.ended?.fileUuid ?? null}
        on:open={openFile}
        on:again={() => void resetLive()}
      />
    {/if}

    <div class="body">
      {#if afterSession && running}
        <div class="after" data-testid="live-after-session">
          <h2>{$t('live.afterSession.title')}</h2>
          <p>{$t('live.afterSession.body')}</p>
        </div>
      {:else}
        <LiveTranscript
          {blocks}
          {displays}
          {generic}
          {speaking}
          bind:follow
          bind:following
        />
      {/if}
      <LiveSpeakerRail
        {chips}
        {displays}
        {names}
        {talk}
        {speaking}
        {generic}
        on:confirm={(e) => confirmSpeaker(e.detail.speaker, e.detail.profileUuid)}
        on:dismiss={(e) => dismissSpeakerSuggestion(e.detail.speaker, e.detail.profileUuid)}
      />
    </div>
  {/if}

  {#if showRecover}
    <LiveRecoverDialog
      backup={state.backup}
      {uploading}
      {uploadFailed}
      on:upload={uploadBackup}
      on:download={saveBackup}
      on:close={() => void resetLive()}
    />
  {/if}

  <ConfirmationModal
    isOpen={leaving !== null}
    title={$t('live.leave.title')}
    message={$t('live.leave.body')}
    confirmText={$t('live.leave.confirm')}
    cancelText={$t('live.leave.cancel')}
    on:confirm={() => void leaveConfirmed()}
    on:cancel={() => (leaving = null)}
  />
</div>

<style>
  .view {
    display: flex;
    flex-direction: column;
    min-block-size: calc(100vh - var(--navbar-height));
  }
  .setup-wrap {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
    padding: var(--space-6) var(--space-4);
  }
  .body {
    flex: 1;
    min-block-size: 0;
    display: flex;
    flex-direction: column;
  }
  .after {
    margin: var(--space-3) var(--space-4);
    padding: var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--card-bg);
    color: var(--text-color);
  }
  @media (min-width: 1024px) {
    .body {
      flex-direction: row;
    }
  }
</style>
