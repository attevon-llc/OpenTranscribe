<!-- The column of link-style buttons under an auth panel (back, cancel, sign out). -->
<div class="auth-panel-actions"><slot /></div>

<style>
  .auth-panel-actions {
    margin-top: var(--space-6);
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }
</style>
