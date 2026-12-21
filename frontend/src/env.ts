import { defineEnvVars } from '@sveltejs/kit/env';

/**
 * Environment variables SvelteKit may read (https://svelte.dev/docs/kit/environment-variables).
 * Since SvelteKit 3 a `%sveltekit.env.X%` placeholder in `app.html` renders only a variable
 * declared here; an undeclared one renders as an empty string.
 */
export const variables = defineEnvVars({
  PUBLIC_THEME_VERSION: {
    public: true,
    static: true,
    description: 'Content digest of static/theme.js, set by vite.config.ts: its cache-busting ?v=.',
  },
  PUBLIC_BOOT_RECOVERY_VERSION: {
    public: true,
    static: true,
    description:
      'Content digest of static/boot-recovery.js, set by vite.config.ts: its cache-busting ?v=.',
  },
});
