<script context="module" lang="ts">
  import { formatDateTime } from '$lib/utils/formatting';
  import { taskStatusLabel } from '$lib/fileStatus/statusLabel';
  export const YOUTUBE_REGISTRY_NAMES = [
    'YOUTUBE_DOWNLOAD_RATE_LIMIT',
    'YOUTUBE_PLAYLIST_STAGGER_ENABLED',
    'YOUTUBE_PLAYLIST_STAGGER_INCREMENT',
    'YOUTUBE_PLAYLIST_STAGGER_MAX_SECONDS',
    'YOUTUBE_PLAYLIST_STAGGER_MIN_SECONDS',
    'YOUTUBE_PRE_DOWNLOAD_JITTER_ENABLED',
    'YOUTUBE_PRE_DOWNLOAD_JITTER_MAX_SECONDS',
    'YOUTUBE_PRE_DOWNLOAD_JITTER_MIN_SECONDS',
  ];
  export interface ConfirmRequest {
    title: string;
    message: string;
    callback: () => void;
  }
</script>

<script lang="ts">
  import TaskStatusLabel from '$components/settings/TaskStatusLabel.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import { onMount, createEventDispatcher } from 'svelte';
  import { toastStore } from '$stores/toast';
  import axiosInstance from '$lib/axios';
  import { t, locale } from '$stores/locale';
  import { getErrorMessage } from '$lib/utils/apiError';
  import RetrySettings from '$components/settings/RetrySettings.svelte';
  import FairShareSettings from '$components/settings/FairShareSettings.svelte';
  import YouTubePolicySettings from '$components/settings/YouTubePolicySettings.svelte';
  import RecoveryActionRow from '$components/settings/RecoveryActionRow.svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import Badge from '$components/ui/Badge.svelte';
  import EngineRoleHealthCard from '$components/settings/EngineRoleHealthCard.svelte';
  import RegistryFields from '$components/settings/RegistryFields.svelte';
  import '$components/settings/transcription/formLayout.css';

  const dispatch = createEventDispatcher<{ requestConfirm: ConfirmRequest }>();

  // The API reports each list as `{ count, items }`.
  interface HealthList<T> {
    count: number;
    items: T[];
  }
  interface StuckTask {
    id: number;
    task_type: string;
    status: string;
    created_at: string;
  }
  interface InconsistentFile {
    uuid: string;
    filename: string;
    status: string | null;
  }
  interface TaskHealth {
    stuck_tasks?: HealthList<StuckTask>;
    inconsistent_files?: HealthList<InconsistentFile>;
  }

  let taskHealthData: TaskHealth | null = null;
  let taskHealthLoading = false;

  onMount(() => {
    void loadTaskHealth();
  });

  async function loadTaskHealth() {
    taskHealthLoading = true;

    try {
      const response = await axiosInstance.get('/tasks/system/health');
      taskHealthData = response.data;
    } catch (err: unknown) {
      console.error('Error loading task health:', err);
      const message = getErrorMessage(err, $t('settings.toast.taskHealthLoadFailed'));
      toastStore.error(message);
    } finally {
      taskHealthLoading = false;
    }
  }

  // Bumped on refresh: the keyed block remounts the engine-role card, which reads the roles again.
  let engineRolesRefresh = 0;

  async function refreshTaskHealth() {
    engineRolesRefresh += 1;
    await loadTaskHealth();
  }

  /** `action` runs after the user confirms; each one catches its own error and toasts it. */
  function showConfirmation(title: string, message: string, action: () => Promise<void>) {
    dispatch('requestConfirm', { title, message, callback: () => void action() });
  }

  function recoverStuckTasks() {
    showConfirmation(
      $t('settings.taskHealth.recoverStuck'),
      $t('settings.taskHealth.confirmRecoverStuck'),
      async () => {
        try {
          await axiosInstance.post('/tasks/recover-stuck-tasks');
          toastStore.success($t('settings.toast.stuckTasksRecoveryInitiated'));
          await refreshTaskHealth();
        } catch (err: unknown) {
          console.error('Error recovering stuck tasks:', err);
          const message = getErrorMessage(err, $t('settings.toast.stuckTasksRecoveryFailed'));
          toastStore.error(message);
        }
      }
    );
  }

  function fixInconsistentFiles() {
    showConfirmation(
      $t('settings.taskHealth.fixInconsistent'),
      $t('settings.taskHealth.confirmFixInconsistent'),
      async () => {
        try {
          await axiosInstance.post('/tasks/fix-inconsistent-files');
          toastStore.success($t('settings.toast.inconsistentFilesFixInitiated'));
          await refreshTaskHealth();
        } catch (err: unknown) {
          console.error('Error fixing inconsistent files:', err);
          const message = getErrorMessage(err, $t('settings.toast.inconsistentFilesFixFailed'));
          toastStore.error(message);
        }
      }
    );
  }

  function startupRecovery() {
    showConfirmation(
      $t('settings.taskHealth.startupRecovery'),
      $t('settings.taskHealth.confirmStartupRecovery'),
      async () => {
        try {
          await axiosInstance.post('/tasks/system/startup-recovery');
          toastStore.success($t('settings.toast.startupRecoveryInitiated'));
          await refreshTaskHealth();
        } catch (err: unknown) {
          console.error('Error running startup recovery:', err);
          const message = getErrorMessage(err, $t('settings.toast.startupRecoveryFailed'));
          toastStore.error(message);
        }
      }
    );
  }

  function recoverAllUserFiles() {
    showConfirmation(
      $t('settings.taskHealth.recoverAllUsers'),
      $t('settings.taskHealth.confirmRecoverAllUsers'),
      async () => {
        try {
          await axiosInstance.post('/tasks/system/recover-all-user-files');
          toastStore.success($t('settings.toast.allUserFilesRecoveryInitiated'));
          await refreshTaskHealth();
        } catch (err: unknown) {
          console.error('Error recovering all user files:', err);
          const message = getErrorMessage(err, $t('settings.toast.allUserFilesRecoveryFailed'));
          toastStore.error(message);
        }
      }
    );
  }

  async function retryTask(taskId: number) {
    try {
      await axiosInstance.post(`/tasks/system/recover-task/${taskId}`);
      toastStore.success($t('settings.toast.taskRetryInitiated'));
      await refreshTaskHealth();
    } catch (err: unknown) {
      console.error('Error retrying task:', err);
      const message = getErrorMessage(err, $t('settings.toast.taskRetryFailed'));
      toastStore.error(message);
    }
  }

  async function retryFile(fileId: string) {
    try {
      await axiosInstance.post(`/tasks/retry/${fileId}`);
      toastStore.success($t('settings.toast.fileRetryInitiated'));
      await refreshTaskHealth();
    } catch (err: unknown) {
      console.error('Error retrying file:', err);
      const message = getErrorMessage(err, $t('settings.toast.fileRetryFailed'));
      toastStore.error(message);
    }
  }

  $: stuckTasks = taskHealthData?.stuck_tasks?.items ?? [];
  $: inconsistentFiles = taskHealthData?.inconsistent_files?.items ?? [];
  $: stuckCount = taskHealthData?.stuck_tasks?.count ?? stuckTasks.length;
  $: inconsistentCount = taskHealthData?.inconsistent_files?.count ?? inconsistentFiles.length;

  type BadgeVariant = 'default' | 'success' | 'warning' | 'error' | 'info';
  function badgeVariant(status: string | null): BadgeVariant {
    switch ((status ?? '').toLowerCase()) {
      case 'completed':
      case 'success':
        return 'success';
      case 'running':
      case 'processing':
      case 'in_progress':
        return 'info';
      case 'pending':
        return 'warning';
      case 'failed':
      case 'error':
        return 'error';
      default:
        return 'default';
    }
  }

  // Narrow screens show a status glyph (named for screen readers) instead of the word.
  const isMobileView = typeof window !== 'undefined' && window.innerWidth < 768;
</script>

<div class="recovery-tab tx-form">
  <div class="section-header-row">
    <p class="section-description">{$t('settings.taskHealth.description')}</p>
    <button
      type="button"
      class="btn btn-secondary btn-refresh"
      on:click={refreshTaskHealth}
      disabled={taskHealthLoading}
    >
      <svg
        class="refresh-icon"
        class:spinning={taskHealthLoading}
        xmlns="http://www.w3.org/2000/svg"
        width="14"
        height="14"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <path
          d="M21.5 2v6h-6M2.5 22v-6h6M2 11.5a10 10 0 0 1 18.8-4.3M22 12.5a10 10 0 0 1-18.8 4.2"
        />
      </svg>
      {taskHealthLoading ? $t('settings.taskHealth.loading') : $t('settings.taskHealth.refresh')}
    </button>
  </div>

  <div class="settings-form">
    <RetrySettings />
    <FairShareSettings />
    <YouTubePolicySettings />
    <RegistryFields names={YOUTUBE_REGISTRY_NAMES} />
    {#key engineRolesRefresh}
      <EngineRoleHealthCard />
    {/key}

    {#if taskHealthLoading}
      <SettingsSkeleton variant="dashboard" label={$t('settings.taskHealth.loadingMessage')} />
    {:else if taskHealthData}
      <SettingsCard
        title={$t('settings.taskHealth.systemRecovery')}
        description={$t('settings.taskHealth.systemRecoveryDesc')}
      >
        <div class="recovery-actions">
          <RecoveryActionRow
            id="stuck"
            title={$t('settings.taskHealth.recoverStuck')}
            help={$t('settings.taskHealth.recoverStuckHelp')}
            buttonLabel={`${$t('settings.taskHealth.recoverStuckButton')} (${stuckCount})`}
            on:run={recoverStuckTasks}
          />
          <RecoveryActionRow
            id="inconsistent"
            title={$t('settings.taskHealth.fixInconsistent')}
            help={$t('settings.taskHealth.fixInconsistentHelp')}
            buttonLabel={`${$t(
              'settings.taskHealth.fixInconsistentButton'
            )} (${inconsistentCount})`}
            on:run={fixInconsistentFiles}
          />
          <RecoveryActionRow
            id="startup"
            title={$t('settings.taskHealth.startupRecovery')}
            help={$t('settings.taskHealth.startupRecoveryHelp')}
            buttonLabel={$t('settings.taskHealth.startupRecoveryButton')}
            on:run={startupRecovery}
          />
          <RecoveryActionRow
            id="all-users"
            title={$t('settings.taskHealth.recoverAllUsers')}
            help={$t('settings.taskHealth.recoverAllUsersHelp')}
            buttonLabel={$t('settings.taskHealth.recoverAllUsersButton')}
            on:run={recoverAllUserFiles}
          />
        </div>
      </SettingsCard>

      {#if stuckTasks.length > 0}
        <SettingsCard title={$t('settings.taskHealth.stuckTasks')}>
          <div class="table-container">
            <table class="data-table">
              <thead>
                <tr>
                  <th>{$t('settings.taskHealth.id')}</th>
                  <th>{$t('common.type')}</th>
                  <th>{$t('common.status')}</th>
                  <th>{$t('settings.statistics.created')}</th>
                  <th>{$t('common.actions')}</th>
                </tr>
              </thead>
              <tbody>
                {#each stuckTasks as task (task.id)}
                  <tr>
                    <td>{task.id}</td>
                    <td>{task.task_type}</td>
                    <td>
                      <Badge variant={badgeVariant(task.status)}>
                        <TaskStatusLabel
                          status={task.status}
                          label={taskStatusLabel($t, task.status)}
                          compact={isMobileView}
                        />
                      </Badge>
                    </td>
                    <td>{formatDateTime(task.created_at, '', $locale)}</td>
                    <td>
                      <button
                        type="button"
                        class="btn btn-secondary btn-sm"
                        on:click={() => retryTask(task.id)}
                      >
                        {$t('settings.taskHealth.retry')}
                      </button>
                    </td>
                  </tr>
                {/each}
              </tbody>
            </table>
          </div>
        </SettingsCard>
      {/if}

      {#if inconsistentFiles.length > 0}
        <SettingsCard title={$t('settings.taskHealth.inconsistentFiles')}>
          <div class="table-container">
            <table class="data-table">
              <thead>
                <tr>
                  <th>{$t('settings.taskHealth.id')}</th>
                  <th>{$t('settings.taskHealth.filename')}</th>
                  <th>{$t('common.status')}</th>
                  <th>{$t('common.actions')}</th>
                </tr>
              </thead>
              <tbody>
                {#each inconsistentFiles as file (file.uuid)}
                  <tr>
                    <td>{file.uuid}</td>
                    <td>{file.filename}</td>
                    <td>
                      <Badge variant={badgeVariant(file.status)}>
                        <TaskStatusLabel
                          status={file.status}
                          label={taskStatusLabel($t, file.status)}
                          compact={isMobileView}
                        />
                      </Badge>
                    </td>
                    <td>
                      <button
                        type="button"
                        class="btn btn-secondary btn-sm"
                        on:click={() => retryFile(file.uuid)}
                      >
                        {$t('settings.taskHealth.retry')}
                      </button>
                    </td>
                  </tr>
                {/each}
              </tbody>
            </table>
          </div>
        </SettingsCard>
      {/if}
    {:else}
      <div class="placeholder-message">
        <p>{$t('settings.taskHealth.clickRefresh')}</p>
      </div>
    {/if}
  </div>
</div>

<style>
  .section-header-row {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: var(--space-4);
    margin-bottom: var(--space-4);
    padding-inline-end: var(--space-8);
  }

  .section-header-row .section-description {
    margin: 0;
  }

  .table-container {
    overflow-x: auto;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
  }

  .data-table {
    width: 100%;
    border-collapse: collapse;
    margin: 0;
    font-size: var(--settings-help-size);
  }

  .data-table th {
    padding: var(--space-2) var(--space-3);
    text-align: start;
    font-size: var(--settings-badge-size);
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--text-secondary);
  }

  .data-table td {
    padding: var(--space-2-5) var(--space-3);
  }

  .placeholder-message {
    text-align: center;
    padding: var(--space-8);
    color: var(--text-secondary);
    font-size: var(--settings-help-size);
  }

  @media (max-width: 768px) {
    .section-header-row {
      flex-direction: column;
      align-items: stretch;
      padding-inline-end: 0;
      gap: var(--space-2);
    }

    .section-header-row .btn-refresh {
      justify-content: center;
      min-height: 44px;
    }

    .data-table th,
    .data-table td {
      padding: var(--space-1-5) var(--space-2);
      font-size: var(--settings-badge-size);
    }
  }
</style>
