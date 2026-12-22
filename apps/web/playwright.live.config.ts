import { defineConfig } from '@playwright/test';

// Synthetic live integration only. Started by apps/api/tests/live_admin_browser.py with a disposable database.
export default defineConfig({
  testDir: './tests-live',
  workers: 1,
  use: { baseURL: 'http://127.0.0.1:4174' },
  webServer: [
    {
      command: 'npm run dev -- --host 127.0.0.1 --port 4174 --strictPort',
      url: 'http://127.0.0.1:4174/private-admin-dev.html',
    },
  ],
});
