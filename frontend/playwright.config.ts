import path from 'node:path';
import { defineConfig } from '@playwright/test';

const repoRoot = path.resolve(import.meta.dirname, '..');
const pythonBin = process.env.ENHANCIA_PYTHON || path.join(repoRoot, '.venv/bin/python');

export default defineConfig({
  testDir: './e2e',
  timeout: 45_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  reporter: 'line',
  use: {
    baseURL: 'http://127.0.0.1:8091',
    headless: true,
    launchOptions: {
      executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH || '/usr/bin/chromium',
      args: ['--no-sandbox'],
    },
  },
  webServer: {
    command: `env E2E_ROOT=/tmp/opencode/enhancia-e2e-root E2E_PORT=8091 E2E_JOB_MS=1500 ${pythonBin} ${repoRoot}/e2e/run_e2e_server.py`,
    url: 'http://127.0.0.1:8091/api/state',
    reuseExistingServer: false,
    timeout: 30_000,
    stdout: 'pipe',
    stderr: 'pipe',
  },
});
