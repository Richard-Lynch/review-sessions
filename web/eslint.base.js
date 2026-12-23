// managed by template-core: the web stack's ESLint rules. eslint.config.js (yours) spreads them and
// adds its own after; a later entry overrides an earlier one, rule by rule.
import comments from '@eslint-community/eslint-plugin-eslint-comments/configs';
import js from '@eslint/js';
import reactHooks from 'eslint-plugin-react-hooks';
import reactRefresh from 'eslint-plugin-react-refresh';
import boundaries from 'eslint-plugin-boundaries';
import { globalIgnores } from 'eslint/config';
import globals from 'globals';
import tseslint from 'typescript-eslint';

// The boundaries plugin's template for the importing file's module, spelled so that this file is
// not Jinja to the repo template (its `{` `{` delimiters).
const SAME_MODULE = `${'{'.repeat(2)}from.element.captured.module${'}'.repeat(2)}`;

export default [
  globalIgnores(['dist', 'coverage', 'scaffold']),
  js.configs.recommended,
  ...tseslint.configs.strictTypeChecked,
  ...tseslint.configs.stylisticTypeChecked,
  reactHooks.configs.flat['recommended-latest'],
  reactRefresh.configs.vite,
  comments.recommended,
  {
    languageOptions: {
      globals: { ...globals.browser, ...globals.node },
      parserOptions: { projectService: true, tsconfigRootDir: import.meta.dirname },
    },
    linterOptions: { reportUnusedDisableDirectives: 'error' },
    rules: {
      eqeqeq: 'error',
      '@typescript-eslint/consistent-type-imports': 'error',
      '@typescript-eslint/switch-exhaustiveness-check': 'error',
      // A suppression names its rule and says why: `// eslint-disable-next-line rule -- why`.
      '@eslint-community/eslint-comments/require-description': 'error',
    },
  },
  // Hex modules (D136): src/modules/<name>/ is domain (zod schemas) < ports < adapters, with ui on
  // the ports and module.tsx wiring them, as python's domain < ports < application < adapters. A
  // module reaches only its own layers and src/common; fakes (test/) are for tests only.
  {
    files: ['src/**/*.{ts,tsx}'],
    plugins: { boundaries },
    settings: {
      'boundaries/elements': [
        { type: 'domain', pattern: 'src/modules/*/domain', capture: ['module'] },
        { type: 'ports', pattern: 'src/modules/*/ports', capture: ['module'] },
        { type: 'adapters', pattern: 'src/modules/*/adapters', capture: ['module'] },
        { type: 'ui', pattern: 'src/modules/*/ui', capture: ['module'] },
        { type: 'fakes', pattern: 'src/modules/*/test', capture: ['module'] },
        // The first that matches classifies a file: the module's own root (module.tsx) after its
        // layers, the app shell (App.tsx, main.tsx) after everything else in src/.
        { type: 'module', pattern: 'src/modules/*', capture: ['module'] },
        { type: 'common', pattern: 'src/common' },
        { type: 'setup', pattern: 'src/test' },
        { type: 'app', pattern: 'src' },
      ],
      'boundaries/files': [{ pattern: '**/*.test.{ts,tsx}', category: 'test' }],
    },
    rules: {
      'boundaries/dependencies': [
        'error',
        {
          default: 'disallow',
          policies: [
            ...[
              ['domain', ['domain']],
              ['ports', ['domain', 'ports']],
              ['adapters', ['domain', 'ports', 'adapters']],
              ['ui', ['domain', 'ports', 'ui']],
              ['fakes', ['domain', 'ports', 'fakes']],
              ['module', ['domain', 'ports', 'adapters', 'ui']],
            ].map(([from, to]) => ({
              from: { element: { type: from } },
              allow: {
                to: [
                  {
                    element: {
                      types: to,
                      captured: { module: SAME_MODULE },
                    },
                  },
                  ...(from === 'domain' || from === 'ports'
                    ? []
                    : [{ element: { type: 'common' } }]),
                ],
              },
            })),
            {
              from: { element: { type: 'common' } },
              allow: { to: { element: { type: 'common' } } },
            },
            {
              from: { element: { type: 'app' } },
              allow: { to: { element: { types: ['common', 'app'] } } },
            },
            {
              // A test may use its own module's fakes, and everything its file may.
              from: { file: { categories: 'test' } },
              allow: {
                to: [
                  {
                    element: {
                      type: 'fakes',
                      captured: { module: SAME_MODULE },
                    },
                  },
                  { element: { types: ['common', 'app'] } },
                ],
              },
            },
          ],
        },
      ],
    },
  },
  {
    // The inner layers are framework-free: React belongs to ui, module.tsx and the app shell.
    files: ['src/modules/*/{domain,ports,adapters}/**'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: ['react', 'react-dom', 'react/*', 'react-dom/*'],
              message: 'React belongs to ui/.',
            },
          ],
        },
      ],
    },
  },
  {
    // module.tsx exports a WebModule, not a component: Fast Refresh reloads the page for it.
    files: ['src/modules/*/module.tsx'],
    rules: { 'react-refresh/only-export-components': 'off' },
  },
];
