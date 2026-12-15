import js from '@eslint/js';
import globals from 'globals';
import reactHooks from 'eslint-plugin-react-hooks';
import tseslint from 'typescript-eslint';

export default [
  { ignores: ['**/node_modules/**', '**/dist/**', 'data/**'] },
  js.configs.recommended,
  ...tseslint.configs.recommended.map((config) => ({
    ...config,
    files: ['apps/web/**/*.ts', 'apps/web/**/*.tsx'],
  })),
  {
    files: ['apps/web/src/**/*.{ts,tsx,js,mjs}'],
    languageOptions: { globals: globals.browser },
    // Only the two classic hook rules; v7's React Compiler rules are not adopted.
    plugins: { 'react-hooks': reactHooks },
    rules: {
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'error',
    },
  },
  {
    files: ['apps/web/tests/**/*.mjs', 'apps/web/vite.config.ts', 'tests/*.cjs'],
    languageOptions: { globals: { ...globals.node, ...globals.browser } },
  },
];
