// This project's ESLint config (seeded by template-core; yours). The template's rules come first
// (eslint.base.js, owned); add or relax rules in entries after them.
import base from './eslint.base.js';

export default [
  ...base,
  {
    rules: {
      // No type assertions: narrow with a zod schema or a type guard. `as const` stays allowed.
      '@typescript-eslint/consistent-type-assertions': ['error', { assertionStyle: 'never' }],
    },
  },
];
