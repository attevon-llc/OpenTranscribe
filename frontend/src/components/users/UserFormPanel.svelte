<script>
  /** Heading of the form. */
  export let title = '';
</script>

<div class="add-user-form">
  <h4>{title}</h4>
  <slot />
</div>

<style>
  .add-user-form {
    background-color: var(--card-background);
    padding: var(--space-4);
    border-radius: var(--radius-sm);
    margin-bottom: var(--space-4);
    border: 1px solid var(--border-color);
    color: var(--text-color);
  }

  .add-user-form h4 {
    font-size: var(--settings-card-title-size);
    margin-bottom: var(--space-4);
  }

  /* The fields come from the slot (the invite and create forms), so they are reached with :global. */
  .add-user-form :global(.form-group) {
    margin-bottom: var(--space-2);
  }

  .add-user-form :global(.form-group label) {
    display: block;
    margin-bottom: var(--space-1);
    font-size: var(--settings-help-size);
  }

  .add-user-form :global(.form-group input),
  .add-user-form :global(.form-group select) {
    width: 100%;
    padding: var(--space-2);
  }

  .add-user-form :global(.role-warning) {
    display: block;
    margin-top: var(--space-1-5);
    padding: var(--space-2) var(--space-2-5);
    border: 1px solid rgba(var(--warning-color-rgb), 0.4);
    border-radius: var(--radius-md);
    background-color: rgba(var(--warning-color-rgb), 0.12);
    color: var(--text-color);
    font-size: var(--settings-help-size);
    line-height: 1.4;
  }

  .add-user-form :global(.create-button) {
    background-color: var(--primary-color);
    color: var(--text-on-solid);
    border: none;
    padding: var(--space-2-5) var(--space-5);
    border-radius: var(--radius-xl);
    cursor: pointer;
    font-size: var(--settings-help-size);
    font-weight: var(--font-weight-medium);
    margin-top: var(--space-2);
    transition: all var(--duration-base) ease;
    box-shadow: var(--shadow-primary);
  }

  .add-user-form :global(.create-button:disabled) {
    opacity: 0.6;
    cursor: not-allowed;
    transform: none;
  }

  .add-user-form :global(.create-button:hover:not(:disabled)),
  .add-user-form :global(.create-button:focus:not(:disabled)) {
    background-color: var(--primary-color);
    color: var(--text-on-solid);
    transform: scale(1.02);
    box-shadow: var(--shadow-primary-hover);
    text-decoration: none;
  }

  .add-user-form :global(.create-button:active:not(:disabled)) {
    transform: scale(1);
  }

  .add-user-form :global(.form-hint) {
    display: block;
    margin-top: var(--space-1);
    color: var(--text-secondary);
    font-size: var(--settings-help-size);
    line-height: 1.4;
  }

  .add-user-form :global(.external-note) {
    margin: 0 0 var(--space-2);
    padding: var(--space-2) var(--space-2-5);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background-color: var(--background-color);
  }

  @media (max-width: 768px) {
    .add-user-form :global(input),
    .add-user-form :global(select) {
      min-height: 44px;
      font-size: var(--font-size-base);
    }

    .add-user-form :global(.create-button) {
      width: 100%;
      min-height: 44px;
    }
  }
</style>
