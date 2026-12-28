import { readFileSync } from 'node:fs';
import { defineConfig } from '@playwright/test';

const hasRootBuild = (() => {
  try {
    return !readFileSync(new URL('./dist/index.html', import.meta.url), 'utf8').includes(
      'src="/admin/',
    );
  } catch {
    return false;
  }
})();

export default defineConfig({
  testDir: './tests/browser',
  fullyParallel: true,
  workers: 4,
  timeout: 30_000,
  use: {
    baseURL: 'http://127.0.0.1:5179',
    headless: true,
    actionTimeout: 5000,
    viewport: { width: 1280, height: 800 },
    trace: 'retain-on-failure',
  },
  webServer: {
    command: `${hasRootBuild ? '' : 'npx vite build && '}npx vite preview --host 127.0.0.1 --port 5179 --strictPort`,
    url: 'http://127.0.0.1:5179',
    reuseExistingServer: false,
  },
});
