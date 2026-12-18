<!-- A bordered hint under an account-lifecycle message. Extra attributes (role, aria-live)
     go to the paragraph. -->
<p class="lifecycle-hint" {...$$restProps}><slot /></p>

<style>
  .lifecycle-hint {
    margin-top: var(--space-4);
    padding: var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background-color: var(--background-color);
    color: var(--text-secondary);
    font-size: var(--font-size-md);
    text-align: center;
  }
</style>
