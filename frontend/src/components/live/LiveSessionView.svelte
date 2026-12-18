<!--
  LiveSessionView.svelte — the orchestrator of the live page (plan 3).

  Reads `liveSession` and renders the phase: setup, the running session (status bar,
  transcript, speaker rail), or the end card. It owns the follow controller,
  turns store state into blocks once per animation frame, and guards leaving the page while a
  session is recording. All session work is in `$lib/live/sessionController`.
-->
<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { beforeNavigate, goto } from '$app/navigation';
  import { resolve } from '$app/paths';
  import { t } from '$stores/app/locale';
  import { translateSpeakerLabel } from '$lib/i18n';
  import Banner from '$components/ui/Banner.svelte';
  import Button from '$components/ui/Button.svelte';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import LiveEndCard from '$components/live/LiveEndCard.svelte';
  import LiveNotice from '$components/live/LiveNotice.svelte';
  import LiveRecoverDialog from '$components/live/LiveRecoverDialog.svelte';
  import LiveSetupCard from '$components/live/LiveSetupCard.svelte';
  import LiveSpeakerRail from '$components/live/LiveSpeakerRail.svelte';
  import LiveStatusBar from '$components/live/LiveStatusBar.svelte';
  import LiveTranscript from '$components/live/LiveTranscript.svelte';
  import { liveIdentityWriter } from '$lib/api/liveSpeakers';
  import { listProfiles } from '$lib/api/speakerClusters';
  import { armAutoRecover, recoverBackup, type RecoverOutcome } from '$lib/live/recoverBackup';
  import { downloadBackup } from '$lib/live/backupDownload';
  import {
    confirmSpeaker,
    dismissSpeakerSuggestion,
    resetLive,
    startLive,
    stopLive,
    type StartLiveRequest,
  } from '$lib/live/sessionController';
  import {
    describeSpeaker,
    speakingNow,
    talkTimes,
    type SpeakerDisplay,
  } from '$lib/live/speakerDisplay';
  import { failureCopy } from '$lib/live/failureCopy';
  import { applyPendingIdentities } from '$lib/live/applyIdentities';
  import { fileStatusSignal, isRefinementComplete } from '$lib/live/refinement';
  import { buildTurnBlocks, type TurnBlock } from '$lib/live/turnBlocks';
  import { createAnnouncer, type Announcer } from '$lib/transcriptCore/announcer';
  import type { FollowScroll } from '$lib/transcriptCore/followScroll';
  import { dispatchLive, liveSession } from '$stores/live/liveSession';
  import { toastStore } from '$stores/app/toast';
  import { websocketStore } from '$stores/websocket/websocket';

  /** Tries to write the confirmed names while the draft is saved and the batch pass runs. */
  const MAX_IDENTITY_ATTEMPTS = 6;
  const RUNNING = ['connecting', 'live', 'recording_only', 'ending'];
  const NO_SPACE_LANGUAGES = new Set(['ja', 'zh', 'ko', 'th']);

  let follow: FollowScroll | null = null;
  let following = true;
  let lastRequest: StartLiveRequest | null = null;
  let announcer: Announcer | null = null;
  let readAloud = false;
  let announcedMinutes = false;
  let announcedRelabels = 0;
  // Speakers a relabel just merged into: their badges ring once (SpeakerBadge's 1.2 s
  // animation, none under reduced motion), then the set empties.
  const RING_MS = 1200;
  let ringing: ReadonlySet<number> = new Set();
  let ringedRelabels = 0;
  let ringTimer: ReturnType<typeof setTimeout> | null = null;
  let spoken = { key: '', length: 0 };
  const announcedSuggestions = new Set<number>();
  let blocks: TurnBlock[] = [];
  // The stage is loaded on first use: most sessions never open it.
  let CaptionStage: typeof import('$components/live/LiveCaptionStage.svelte').default | null = null;
  let captionsOpen = false;
  let frameHandle = 0;
  let identityAttempts = 0;
  let applyingIdentities = false;
  let identityFailureShown = false;
  let names = new Map<string, string>();
  let namesRequested = false;
  // Settles once the profile names are in `names`: a confirmed identity is written by name.
  let namesReady: Promise<void> = Promise.resolve();
  let leaving: { url: URL } | null = null;
  let uploading = false;
  let recoverOutcome: RecoverOutcome | null = null;
  let cancelAutoRecover: (() => void) | null = null;
  let recoverArmed = false;

  $: state = $liveSession;
  $: phase = state.phase;
  $: running = RUNNING.includes(phase);
  $: if (!running) captionsOpen = false;
  $: afterSession =
    state.ready?.captions === 'after_session' || state.session?.captions === 'after_session';
  $: joiner = NO_SPACE_LANGUAGES.has(lastRequest?.language ?? '') ? '' : ' ';
  $: chips = Object.values(state.transcript.speakers);
  $: displays = new Map<number, SpeakerDisplay>(
    chips.map((chip) => [chip.speaker, describeSpeaker(chip, names, generic(chip.speaker))])
  );
  $: speaking = speakingNow(state.transcript, state.transcript.lastSeq > 0 ? latestT() : 0);
  $: talk = talkTimes(state.transcript.turns);
  $: failure = state.failure;
  $: showRecover = phase === 'error' && failure !== null && failureCopy(failure).offersBackup;
  $: if ((running || state.pendingIdentities.length > 0) && !namesRequested) loadNames();
  $: profiles = [...names].map(([uuid, name]) => ({ uuid, name }));
  // Rebuild the blocks at most once per animation frame, however many events arrived.
  $: scheduleBlocks(state);

  const generic = (speaker: number) => translateSpeakerLabel(`SPEAKER_${speaker}`);

  // One quiet voice (principle P4): partials are never announced, committed lines only on opt-in,
  // status messages are throttled by the announcer. Error and busy banners carry their own live role.
  function announceTimeLeft(left: number) {
    if (!announcer || announcedMinutes || left > 300 || latestT() <= 0) return;
    announcedMinutes = true;
    announcer.announce('status', $t('live.status.minutesLeft'));
  }

  function announceRelabels(relabels: readonly { from: number; to: number }[]) {
    if (!announcer) return;
    for (const { from, to } of relabels.slice(announcedRelabels)) {
      announcer.announce(
        'status',
        $t('live.speaker.relabeled', { from: generic(from), to: generic(to) })
      );
    }
    announcedRelabels = relabels.length;
  }

  function ringRelabels(relabels: readonly { from: number; to: number }[]) {
    if (relabels.length <= ringedRelabels) {
      ringedRelabels = relabels.length;
      return;
    }
    ringing = new Set(relabels.slice(ringedRelabels).map((r) => r.to));
    ringedRelabels = relabels.length;
    if (ringTimer) clearTimeout(ringTimer);
    ringTimer = setTimeout(() => {
      ringing = new Set();
      ringTimer = null;
    }, RING_MS);
  }

  function announceSuggestions(list: typeof chips, known: ReadonlyMap<string, string>) {
    if (!announcer) return;
    for (const chip of list) {
      const profile = chip.suggestion?.profileUuid;
      if (!profile || !known.has(profile) || announcedSuggestions.has(chip.speaker)) continue;
      announcedSuggestions.add(chip.speaker);
      announcer.announce(
        'status',
        $t('live.identity.announceSuggestion', { speaker: generic(chip.speaker) })
      );
    }
  }

  function speakNewLines(list: readonly TurnBlock[]) {
    const last = list.filter((b) => b.settled).at(-1);
    if (!announcer || !readAloud || !last) return;
    const from = spoken.key === last.key ? spoken.length : 0;
    const fresh = last.committed.slice(from).trim();
    spoken = { key: last.key, length: last.committed.length };
    if (fresh) announcer.announce('lines', fresh);
  }

  function latestT(): number {
    return state.transcript.utterances.at(-1)?.committed.at(-1)?.end ?? 0;
  }

  // The frame reads the NEWEST state, not the one that scheduled it: events that arrive before
  // the frame fires are folded into the same rebuild.
  function scheduleBlocks(_trigger: typeof state) {
    if (frameHandle || typeof requestAnimationFrame === 'undefined') return;
    frameHandle = requestAnimationFrame(() => {
      frameHandle = 0;
      blocks = buildTurnBlocks(state.transcript, blocks, latestT(), joiner);
    });
  }

  // The draft is saved when the session hands off, so its speaker rows may not exist yet: a
  // choice without a row stays pending and the next change of the file's status tries again.
  async function applyIdentities(fileUuid: string) {
    applyingIdentities = true;
    identityAttempts += 1;
    try {
      await namesReady;
      const result = await applyPendingIdentities(
        liveIdentityWriter,
        fileUuid,
        state.pendingIdentities,
        names
      );
      if (result.applied.length > 0) {
        dispatchLive({ type: 'identities_applied', applied: result.applied });
        toastStore.success($t('live.identity.applied'));
      }
      if (result.failed.length > 0 && !identityFailureShown) {
        identityFailureShown = true;
        toastStore.error($t('live.identity.applyFailed'));
      }
    } catch {
      // The file's speakers could not be listed yet; the next status change tries again.
    } finally {
      applyingIdentities = false;
    }
  }

  function onHandoff(current: typeof phase, fileUuid: string, _fileSignal: string) {
    const handedOff = current === 'refining' || current === 'ended';
    if (!handedOff || !fileUuid || applyingIdentities) return;
    if (state.pendingIdentities.length === 0 || identityAttempts >= MAX_IDENTITY_ATTEMPTS) return;
    void applyIdentities(fileUuid);
  }

  function loadNames() {
    namesRequested = true;
    namesReady = listProfiles().then(
      (list) => {
        names = new Map(list.map((p) => [p.uuid, p.name]));
      },
      () => {
        names = new Map();
      }
    );
  }

  function begin(event: CustomEvent<StartLiveRequest>) {
    lastRequest = event.detail;
    blocks = [];
    namesRequested = false;
    announcedMinutes = false;
    identityAttempts = 0;
    identityFailureShown = false;
    announcedRelabels = 0;
    ringedRelabels = 0;
    announcedSuggestions.clear();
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
    cancelAutoRecover?.();
    cancelAutoRecover = null;
    if (!state.session || !state.backup || uploading) return;
    uploading = true;
    recoverOutcome = await recoverBackup(state.session.session_uuid, state.backup);
    uploading = false;
  }

  // The server drops an empty lost session after `live.abandon_after_s`: post before that.
  // Armed once per dialog; the reactive line depends only on `offered`.
  function armRecover(offered: boolean) {
    if (!offered || recoverArmed) return;
    recoverArmed = true;
    cancelAutoRecover = armAutoRecover(() => void uploadBackup());
  }
  $: armRecover(showRecover && state.backup !== null && state.session !== null);

  async function closeRecover() {
    cancelAutoRecover?.();
    cancelAutoRecover = null;
    recoverArmed = false;
    recoverOutcome = null;
    await resetLive();
  }

  function saveBackup() {
    if (state.backup) downloadBackup(state.backup, 'live-session-backup.webm');
  }

  async function openCaptions() {
    CaptionStage ??= (await import('$components/live/LiveCaptionStage.svelte')).default;
    captionsOpen = true;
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

  $: if (running && state.session) announceTimeLeft(state.session.max_duration_s - latestT());
  $: announceRelabels(state.transcript.relabels);
  $: ringRelabels(state.transcript.relabels);
  $: announceSuggestions(chips, names);
  $: if (readAloud) speakNewLines(blocks);

  $: onHandoff(
    phase,
    state.ended?.fileUuid ?? '',
    fileStatusSignal($websocketStore.notifications, state.ended?.fileUuid ?? '')
  );

  // After Stop the batch pass refines the transcript; the file's own status notifications say
  // when it is done, so nothing is polled.
  $: if (
    phase === 'refining' &&
    state.ended &&
    isRefinementComplete($websocketStore.notifications, state.ended.fileUuid)
  ) {
    dispatchLive({ type: 'refined' });
  }

  onMount(() => {
    announcer = createAnnouncer({ minGapMs: 2000, categoryGapMs: { status: 5000 } });
  });

  onDestroy(() => {
    cancelAutoRecover?.();
    announcer?.destroy();
    if (frameHandle) cancelAnimationFrame(frameHandle);
    if (ringTimer) clearTimeout(ringTimer);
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
        {readAloud}
        on:stop={() => void stopLive()}
        on:togglefollow={toggleFollow}
        on:opencaptions={() => void openCaptions()}
        on:togglereadaloud={() => {
          readAloud = !readAloud;
          spoken = {
            key: blocks.filter((b) => b.settled).at(-1)?.key ?? '',
            length: blocks.filter((b) => b.settled).at(-1)?.committed.length ?? 0,
          };
        }}
      />
    {/if}

    {#if running && state.transcript.outOfSync}
      <Banner tone="warning" testid="live-out-of-sync">{$t('live.outOfSync')}</Banner>
    {/if}

    {#if state.archiveLost}
      <Banner tone="error" testid="live-archive-lost">
        <p>
          {$t(
            phase === 'refining' || phase === 'ended'
              ? 'live.archive.lostEnded'
              : 'live.archive.lost'
          )}
        </p>
        {#if state.backup}
          <Button
            size="sm"
            variant="secondary"
            on:click={saveBackup}
            data-testid="live-archive-download"
          >
            {$t('live.recover.download')}
          </Button>
        {/if}
      </Banner>
    {:else if state.archiveDelayed}
      <Banner tone="warning" testid="live-archive-delayed">{$t('live.archive.delayed')}</Banner>
    {/if}

    {#if phase === 'recording_only'}
      <Banner tone="warning" testid="live-recording-only">{$t('live.recordingOnly')}</Banner>
    {/if}

    {#if phase === 'refining' || phase === 'ended'}
      <LiveEndCard
        {phase}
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
          {ringing}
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
        on:name={(e) => confirmSpeaker(e.detail.speaker, e.detail.profileUuid)}
        {profiles}
      />
    </div>
  {/if}

  {#if captionsOpen && CaptionStage}
    <svelte:component
      this={CaptionStage}
      {blocks}
      {displays}
      {generic}
      {joiner}
      on:close={() => (captionsOpen = false)}
    />
  {/if}

  {#if showRecover}
    <LiveRecoverDialog
      backup={state.backup}
      {failure}
      {uploading}
      outcome={recoverOutcome}
      on:upload={uploadBackup}
      on:download={saveBackup}
      on:close={() => void closeRecover()}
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
