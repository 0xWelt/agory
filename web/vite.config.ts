import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { defineConfig, lazyPlugins } from 'vite-plus';
export default defineConfig({
  fmt: {
    ignorePatterns: ['dist/**', 'node_modules/**', 'package-lock.json'],
    semi: true,
    singleQuote: true,
    trailingComma: 'all',
    printWidth: 100,
    tabWidth: 2,
    useTabs: false,
    sortTailwindcss: {
      stylesheet: './src/index.css',
    },
  },
  lint: {
    ignorePatterns: ['dist/**', 'node_modules/**'],
    plugins: ['react', 'typescript', 'oxc'],
    rules: {
      'react/rules-of-hooks': 'error',
      'react/only-export-components': ['warn', { allowConstantExport: true }],
      'vite-plus/prefer-vite-plus-imports': 'error',
    },
    options: {
      typeAware: true,
      typeCheck: true,
    },
    jsPlugins: [
      {
        name: 'vite-plus',
        specifier: 'vite-plus/oxlint-plugin',
      },
    ],
  },
  plugins: lazyPlugins(() => [react(), tailwindcss()]),
  server: {
    strictPort: true,
    proxy: {
      '/health': 'http://127.0.0.1:8000',
      // The server checks the original browser Origin against Host, including its port.
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: false },
      '/download/': 'http://127.0.0.1:8000',
      '/cdn/okex/traderecords/': 'http://127.0.0.1:8000',
      '/ws': {
        target: 'ws://127.0.0.1:8000',
        ws: true,
        changeOrigin: false,
        rewriteWsOrigin: false,
      },
    },
  },
});
