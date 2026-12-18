<script>
  import { theme, toggleTheme } from '$stores/app/theme';
  import { t } from '$stores/app/locale';

  // Determine whether to show the toggle as checked (dark mode)
  $: isDarkMode = $theme === 'dark';
</script>

<label class="theme-toggle" title={$t('theme.toggle')}>
  <!-- The wrapping <label> is an implicit label, but it contains only SVG icons and no text,
       so it supplies no accessible name and axe's `label` rule fires. A screen reader
       announced this as a bare "checkbox". `title` on the label is not a substitute — it is
       not an accessible name for the INPUT. Caught by #972's fixture page, which renders the
       app chrome on a surface where nothing else was competing for the finding. -->
  <input
    type="checkbox"
    aria-label={$t('theme.toggle')}
    checked={isDarkMode}
    on:change={toggleTheme}
  />
  <div class="toggle-track">
    <!-- Sun icon (visible in light mode) -->
    <div class="icon sun-icon">
      <svg
        xmlns="http://www.w3.org/2000/svg"
        viewBox="0 0 24 24"
        width="16"
        height="16"
        fill="none"
      >
        <!-- Sun center circle -->
        <circle cx="12" cy="12" r="4" fill="currentColor" stroke="currentColor" stroke-width="2" />

        <!-- Perfectly symmetrical rays -->
        <!-- Vertical rays -->
        <line
          x1="12"
          y1="2"
          x2="12"
          y2="4"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
        />
        <line
          x1="12"
          y1="20"
          x2="12"
          y2="22"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
        />

        <!-- Horizontal rays -->
        <line
          x1="2"
          y1="12"
          x2="4"
          y2="12"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
        />
        <line
          x1="20"
          y1="12"
          x2="22"
          y2="12"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
        />

        <!-- Diagonal rays - top left to bottom right -->
        <line
          x1="6.34"
          y1="6.34"
          x2="4.93"
          y2="4.93"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
        />
        <line
          x1="19.07"
          y1="19.07"
          x2="17.66"
          y2="17.66"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
        />

        <!-- Diagonal rays - top right to bottom left -->
        <line
          x1="6.34"
          y1="17.66"
          x2="4.93"
          y2="19.07"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
        />
        <line
          x1="19.07"
          y1="4.93"
          x2="17.66"
          y2="6.34"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
        />
      </svg>
    </div>

    <!-- Moon icon (visible in dark mode) -->
    <div class="icon moon-icon">
      <svg
        xmlns="http://www.w3.org/2000/svg"
        viewBox="0 0 24 24"
        width="16"
        height="16"
        fill="none"
      >
        <path
          d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"
          fill="currentColor"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      </svg>
    </div>

    <!-- Slider circle -->
    <div class="toggle-thumb"></div>
  </div>
</label>

<style>
  /* Toggle container */
  .theme-toggle {
    position: relative;
    display: inline-block;
    width: 56px;
    height: 28px;
    margin: 0 var(--space-2);
  }

  /* Hide the input */
  .theme-toggle input {
    opacity: 0;
    width: 0;
    height: 0;
    position: absolute;
  }

  /* Toggle track background */
  .toggle-track {
    position: relative;
    cursor: pointer;
    width: 100%;
    height: 100%;
    background-color: var(--surface-secondary);
    border-radius: var(--radius-pill);
    transition: all var(--duration-slow) ease;
    /* Ensure strong outline is visible in both modes */
    border: 2px solid var(--control-border);
    box-shadow: var(--shadow-sm);
    display: flex;
    align-items: center;
  }

  /* Icons container and positioning */
  .icon {
    position: absolute;
    top: 50%;
    transform: translateY(-50%);
    width: 18px;
    height: 18px;
    display: flex;
    align-items: center;
    justify-content: center;
    z-index: var(--z-base);
    pointer-events: none; /* Ensure clicks pass through to the track */
  }

  /* Position sun on left side */
  .sun-icon {
    color: var(--warning-solid);
    inset-inline-start: 7px;
    opacity: 1;
    transition: opacity var(--duration-slow) ease;
  }

  /* Position moon on right side */
  .moon-icon {
    color: var(--text-secondary);
    inset-inline-end: 7px;
    opacity: 1;
    transition: opacity var(--duration-slow) ease;
  }

  /* Toggle thumb (the sliding circle) */
  .toggle-thumb {
    position: absolute;
    top: 50%;
    inset-inline-start: 3px;
    width: 22px;
    height: 22px;
    border-radius: var(--radius-round);
    background-color: var(--text-on-solid);
    transition: transform var(--duration-slow) ease;
    box-shadow: var(--shadow-md);
    z-index: calc(var(--z-base) + 1);
    transform: translateY(-50%); /* Perfect vertical centering */
  }

  /* Move the thumb when checked */
  input:checked + .toggle-track .toggle-thumb {
    transform: translateX(26px) translateY(-50%); /* Maintain vertical centering while moving horizontally */
  }

  /* The thumb starts at the inline-start edge, which is the right edge in RTL, so it slides left. */
  :global([dir='rtl']) input:checked + .toggle-track .toggle-thumb {
    transform: translateX(-26px) translateY(-50%);
  }
</style>
