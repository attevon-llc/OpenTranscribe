import js from '@eslint/js';
import tseslint from 'typescript-eslint';
import svelte from 'eslint-plugin-svelte';
import jsdoc from 'eslint-plugin-jsdoc';
import prettier from 'eslint-config-prettier';
import globals from 'globals';
import { kitConfig } from './kit.config.js';

/**
 * Flat ESLint config for Svelte 5 + TypeScript.
 *
 * Intentionally LENIENT at first (Phase 0.2): the goal is to wire linting into CI
 * and pre-commit without blocking the refactor. Strictness (no-explicit-any →
 * error, a11y cleanup) is ratcheted up in Phase 4.7 / Phase 6 as the codebase is
 * brought up to standard. Prettier owns all formatting (eslint-config-prettier
 * disables stylistic rules).
 */
export default tseslint.config(
  {
    ignores: [
      'build/',
      '.svelte-kit/',
      'dist/',
      // `npm run test:coverage` output (the lcov HTML report ships its own scripts).
      'coverage/',
      'node_modules/',
      'static/',
      // Generated build output, vendored third-party sources, and binary test fixtures
      // (issue #473) — not our code. test/fixtures/ specifically because ts_aac.ts is an
      // MPEG transport stream, not TypeScript — eslint's parser chokes on the extension clash.
      'ffmpeg-wasm-build/dist/',
      'ffmpeg-wasm-build/test/node_modules/',
      'ffmpeg-wasm-build/test/fixtures/',
      'ffmpeg-wasm-build/src/',
      // Generated from backend/openapi.json (`npm run generate:api-types`).
      'src/lib/api/generated/',
      // Generated from the live protocol schema (`npm run generate:live-types`).
      'src/lib/live/generated/',
    ],
  },
  {
    // A disable comment that no longer suppresses anything is dead weight that hides the next
    // real finding on its line (https://eslint.org/docs/latest/use/configure/rules#report-unused-disable-directives).
    linterOptions: { reportUnusedDisableDirectives: 'error' },
  },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  ...svelte.configs.recommended,
  prettier,
  ...svelte.configs.prettier,
  {
    // Doc comments that are wrong or malformed (a @param naming a removed argument, an unknown
    // tag, a type repeated in a TypeScript file). flat/recommended-typescript reports at WARNING
    // severity, so scripts/guards/check_eslint_ratchet.py baselines today's findings and fails a
    // new one; fix the existing ones as files are touched and run the guard with --tighten.
    // Missing-comment rules (require-jsdoc, require-param) stay off: the ratchet is about
    // correctness of what is written, not about writing more.
    // https://github.com/gajus/eslint-plugin-jsdoc#configuration
    files: ['src/**/*.{ts,js,svelte}'],
    ...jsdoc.configs['flat/recommended-typescript'],
    rules: {
      ...jsdoc.configs['flat/recommended-typescript'].rules,
      'jsdoc/require-jsdoc': 'off',
      'jsdoc/require-param': 'off',
      'jsdoc/require-returns': 'off',
      'jsdoc/require-param-description': 'off',
      'jsdoc/require-returns-description': 'off',
      'jsdoc/require-yields': 'off',
      'jsdoc/require-property-description': 'off',
    },
  },
  {
    // Svelte components whose <script> is plain JavaScript: their JSDoc types ARE the type system
    // (svelte-check reads them), so jsdoc/no-types and the typed check-tag-names of the TypeScript
    // flavour above, which call a type in a JSDoc tag redundant and which lint:fix enforces by
    // deleting it, would strip real types. A component converted to lang="ts" leaves this list.
    files: [
      'src/components/comments/CommentSection.svelte',
      'src/components/fileDetail/SpeakerStats.svelte',
      'src/components/settings/FirstRunWizard.svelte',
      'src/components/users/UserManagementTable.svelte',
    ],
    rules: {
      ...jsdoc.configs['flat/recommended-typescript'].rules,
      'jsdoc/no-types': 'off',
      'jsdoc/check-tag-names': ['warn', { typed: false }],
      'jsdoc/require-jsdoc': 'off',
      'jsdoc/require-param': 'off',
      'jsdoc/require-returns': 'off',
      'jsdoc/require-param-description': 'off',
      'jsdoc/require-returns-description': 'off',
      'jsdoc/require-yields': 'off',
      'jsdoc/require-property-description': 'off',
      'jsdoc/reject-any-type': 'off',
      'jsdoc/reject-function-type': 'off',
    },
  },
  {
    languageOptions: {
      globals: { ...globals.browser, ...globals.node },
    },
  },
  {
    files: ['**/*.svelte', '**/*.svelte.ts', '**/*.svelte.js'],
    languageOptions: {
      parserOptions: {
        parser: tseslint.parser,
        svelteConfig: kitConfig,
      },
    },
    rules: {
      // typescript-eslint's no-unused-vars crashes on svelte-eslint-parser nodes (a bare
      // `$: x = 1` is enough; still true on typescript-eslint 8.72.1 + eslint-plugin-svelte
      // 3.24.1). Unused locals in .svelte are ratcheted by scripts/guards/check_svelte_unused.py
      // (tsconfig.ratchets.json) instead. Re-test upstream before removing this block.
      '@typescript-eslint/no-unused-vars': 'off',
      'no-unused-vars': 'off',
    },
  },
  {
    // Rules that were once ratcheted legacy debt. Every judgement rule below is now an
    // error; the baseline in scripts/guards/baselines/eslint.txt holds no entry for them.
    rules: {
      '@typescript-eslint/no-explicit-any': 'error',
      '@typescript-eslint/no-unused-vars': [
        'error',
        { argsIgnorePattern: '^_', varsIgnorePattern: '^_', caughtErrorsIgnorePattern: '^_' },
      ],
      '@typescript-eslint/no-unused-expressions': 'error',
      'no-undef': 'off', // TS + svelte handle this; avoids false positives on browser/Svelte globals
      'no-case-declarations': 'warn',
      'no-empty': 'error',
      'prefer-const': 'error',
      // Added to `recommended` by the eslint 9->10 bump. It cannot see that a `$:` block re-runs,
      // so the legacy edge-detect idiom (`let seen; $: if (x !== seen) { seen = x; ... }`) reads
      // as a dead store. That bookkeeping lives in a named function called as `$: sync(x)`.
      'no-useless-assignment': 'error',
      'svelte/require-each-key': 'error',
      'svelte/no-navigation-without-resolve': 'error',
      'svelte/prefer-svelte-reactivity': 'error',
      'svelte/infinite-reactive-loop': 'error',
      'svelte/no-unused-svelte-ignore': 'error',
      'svelte/no-at-html-tags': 'error', // only SanitizedHtml, ChatMarkdown and LegalProse hold one, each with a written reason
      'svelte/no-useless-mustaches': 'error',
      'svelte/no-immutable-reactive-statements': 'error',
      'svelte/no-reactive-reassign': 'error',
      // Repo convention is the $lib/$components/$stores aliases. Assets have no alias, and
      // neither have the build scripts in frontend/scripts and the project-root vite.config /
      // kit.config.js, which the gate tests in src/build-checks/ import two levels up. The
      // patterns are gitignore-style: '!../..' opens that folder and '../../*' closes all of it
      // but the four entries named after it.
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: [
                '../*',
                '!../assets',
                '!../assets/*',
                '!../..',
                '../../*',
                '!../../scripts',
                '!../../scripts/*',
                '!../../vite.config',
                '!../../kit.config.js',
              ],
              message:
                'Use the $lib, $components or $stores alias instead of a relative ../ import.',
            },
          ],
        },
      ],
    },
  },
  {
    // Function-size gates (code-debt plan G-b). Thresholds: complexity 15 matches the backend
    // ratchet (ESLint's own default is 20), max-depth 4 is the ESLint default, and
    // max-lines-per-function 150 counts code only. All three are errors: the baseline reached 0
    // and the fix for a finding is to extract a named function or module, not to suppress it.
    rules: {
      complexity: ['error', 15],
      'max-depth': ['error', 4],
      'max-lines-per-function': ['error', { max: 150, skipBlankLines: true, skipComments: true }],
    },
  },
  {
    // The build, audit and check tooling in scripts/ (Node ESM, linted since the lint-parity
    // pass). Seven of its functions (in check-bundle-budget.mjs and frontend-test-audit/) predate
    // the complexity gate; they stay warnings, counted per file by guard-eslint-ratchet
    // (baselines/eslint.txt) so none can grow, and every other rule is an error as in src/.
    files: ['scripts/**/*.{js,mjs}'],
    rules: { complexity: ['warn', 15] },
  },
  {
    // Test files: allow test globals and looser typing.
    files: ['**/*.{test,spec}.{ts,js}', 'src/test-setup.ts'],
    languageOptions: { globals: { ...globals.node } },
    rules: { '@typescript-eslint/no-explicit-any': 'off' },
  },
  {
    // MUST be last: re-asserts the disable above after the lenient block re-enables it.
    // See check_svelte_unused.py for what covers .svelte files.
    files: ['**/*.svelte', '**/*.svelte.ts', '**/*.svelte.js'],
    rules: {
      '@typescript-eslint/no-unused-vars': 'off',
      'no-unused-vars': 'off',
    },
  }
);
