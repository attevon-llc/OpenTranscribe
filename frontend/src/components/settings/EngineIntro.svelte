<!--
  EngineIntro.svelte — what the Speaker Engine tab is for.

  One line says what the switch is (a runtime choice of which model families the engine may
  serve, not an installer). The longer explanation sits behind "How it works", closed by default.
  Nothing here writes anything.
-->
<script lang="ts">
  import { t } from '$stores/app/locale';
  import ExpandableSection from '$components/ui/ExpandableSection.svelte';
</script>

<div class="engine-intro" data-testid="engine-intro">
  <p class="summary">{$t('settings.engineSettings.intro.summary')}</p>
  <ExpandableSection title={$t('settings.engineSettings.intro.howItWorks')}>
    <p>{$t('settings.engineSettings.intro.details')}</p>
  </ExpandableSection>
</div>

<style>
  .engine-intro {
    padding: var(--space-3-5) var(--space-4);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background: var(--background-color);
    font-size: var(--settings-help-size);
    line-height: 1.5;
    color: var(--text-secondary);
  }

  .engine-intro p {
    margin: var(--space-2) 0 0;
  }

  .engine-intro p.summary {
    margin-top: 0;
    color: var(--text-color);
  }

  .engine-intro :global(.expandable) {
    margin-top: var(--space-2);
    border-bottom: none;
  }

</style>
