import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';

const configHtml = fs.readFileSync(
  path.resolve(
    import.meta.dirname,
    '../../jellyfin-plugin/Enhancia.Plugin/Configuration/config.html',
  ),
  'utf8',
);

type ConfigState = {
  config: Record<string, unknown>;
  loadReject: string | null;
  updateReject: string | null;
  updates: Array<Record<string, unknown>>;
  processed: unknown[];
  loadingShown: number;
  loadingHidden: number;
  alertCalls: string[];
};

const configBodyHtml = configHtml.replace(/<head>[\s\S]*?<\/head>/i, '');

async function openConfigPage(page: Page, initialUrl: string) {
  await page.route('**/config-page.html*', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'text/html; charset=utf-8',
      // Jellyfin injects the page content without its <head>, so head-only styles are lost.
      body: configBodyHtml,
    }),
  );
  await page.addInitScript((configUrl: string) => {
    const state = {
      config: { EnhanciaUrl: configUrl },
      loadReject: null as string | null,
      updateReject: null as string | null,
      updates: [] as Array<Record<string, unknown>>,
      processed: [] as unknown[],
      loadingShown: 0,
      loadingHidden: 0,
      alertCalls: [] as string[],
    };
    (window as unknown as { __configState: typeof state }).__configState = state;
    (window as unknown as { alert: (message: string) => void }).alert = (
      message: string,
    ) => {
      state.alertCalls.push(String(message));
    };
    (window as unknown as { ApiClient: unknown }).ApiClient = {
      getPluginConfiguration: async () => {
        const current = (
          window as unknown as { __configState: typeof state }
        ).__configState;
        if (current.loadReject) {
          throw new Error(current.loadReject);
        }
        return JSON.parse(JSON.stringify(current.config));
      },
      updatePluginConfiguration: async (
        pluginId: string,
        config: Record<string, unknown>,
      ) => {
        const current = (
          window as unknown as { __configState: typeof state }
        ).__configState;
        if (current.updateReject) {
          throw new Error(current.updateReject);
        }
        current.updates.push({ pluginId, ...config });
        current.config = JSON.parse(JSON.stringify(config));
        return { ok: true };
      },
    };
    (window as unknown as { Dashboard: unknown }).Dashboard = {
      showLoadingMsg: () => {
        (
          window as unknown as { __configState: typeof state }
        ).__configState.loadingShown += 1;
      },
      hideLoadingMsg: () => {
        (
          window as unknown as { __configState: typeof state }
        ).__configState.loadingHidden += 1;
      },
      processPluginConfigurationUpdateResult: (result: unknown) => {
        (
          window as unknown as { __configState: typeof state }
        ).__configState.processed.push(result);
        return Promise.resolve();
      },
    };
  }, initialUrl);
  await page.goto('/config-page.html');
  await page.evaluate(() => {
    document
      .querySelector('.configPage')
      ?.dispatchEvent(new Event('pageshow'));
  });
}

async function configState(page: Page): Promise<ConfigState> {
  return page.evaluate(
    () =>
      (window as unknown as { __configState: ConfigState }).__configState,
  );
}

test('Jellyfin plugin config page loads, validates and saves the server URL', async ({
  page,
}) => {
  await openConfigPage(page, 'http://existing:8090');
  await expect(page.locator('.enhancia-config-heading svg')).toBeVisible();
  await expect(page.locator('.enhancia-config-heading')).toContainText('Enhancia');
  const headingBox = await page
    .locator('.enhancia-config-heading')
    .boundingBox();
  const markBox = await page.locator('.enhancia-config-mark').boundingBox();
  const svgBox = await page.locator('.enhancia-config-mark svg').boundingBox();
  expect(headingBox).not.toBeNull();
  expect(markBox).not.toBeNull();
  expect(svgBox).not.toBeNull();
  expect(markBox!.width).toBeLessThanOrEqual(48);
  expect(markBox!.height).toBeLessThanOrEqual(48);
  expect(svgBox!.width).toBeCloseTo(markBox!.width, 0);
  expect(svgBox!.height).toBeCloseTo(markBox!.height, 0);
  expect(headingBox!.height).toBeLessThan(80);
  const input = page.locator('#enhanciaUrl');
  const errorElement = page.locator('#enhanciaUrlError');
  await expect(input).toHaveValue('http://existing:8090');
  await expect(input).toHaveAttribute('aria-invalid', 'false');
  await expect(input).toHaveAttribute('aria-describedby', /enhanciaUrlHelp/);
  await expect(input).toHaveAttribute('aria-describedby', /enhanciaUrlError/);
  await expect(errorElement).toHaveAttribute('role', 'alert');
  let state = await configState(page);
  expect(state.loadingShown).toBeGreaterThan(0);
  expect(state.loadingShown).toBe(state.loadingHidden);

  await input.fill('not a url');
  await page.locator('.configForm button[type="submit"]').click();
  await expect(errorElement).toBeVisible();
  await expect(errorElement).toContainText('http:// or https://');
  await expect(input).toHaveAttribute('aria-invalid', 'true');
  state = await configState(page);
  expect(state.updates).toEqual([]);
  expect(state.alertCalls).toEqual([]);

  await input.fill('ftp://host:8090');
  await page.locator('.configForm button[type="submit"]').click();
  await expect(errorElement).toBeVisible();
  await expect(errorElement).toContainText('http:// or https://');
  await expect(input).toHaveAttribute('aria-invalid', 'true');
  state = await configState(page);
  expect(state.updates).toEqual([]);
  expect(state.alertCalls).toEqual([]);

  await input.fill('http://host:8090/path?token=1');
  await page.locator('.configForm button[type="submit"]').click();
  await expect(errorElement).toBeVisible();
  await expect(errorElement).toContainText('query string or fragment');
  await expect(input).toHaveAttribute('aria-invalid', 'true');
  state = await configState(page);
  expect(state.updates).toEqual([]);
  expect(state.alertCalls).toEqual([]);

  await input.fill('http://host:8090#section');
  await page.locator('.configForm button[type="submit"]').click();
  await expect(errorElement).toBeVisible();
  await expect(errorElement).toContainText('query string or fragment');
  state = await configState(page);
  expect(state.updates).toEqual([]);
  expect(state.alertCalls).toEqual([]);

  await input.fill('http://host:70000');
  await page.locator('.configForm button[type="submit"]').click();
  await expect(errorElement).toBeVisible();
  await expect(errorElement).toContainText('valid port');
  await expect(input).toHaveAttribute('aria-invalid', 'true');
  state = await configState(page);
  expect(state.updates).toEqual([]);
  expect(state.alertCalls).toEqual([]);

  await input.fill('http://host:0');
  await page.locator('.configForm button[type="submit"]').click();
  await expect(errorElement).toBeVisible();
  await expect(errorElement).toContainText('valid port');
  state = await configState(page);
  expect(state.updates).toEqual([]);
  expect(state.alertCalls).toEqual([]);

  await input.fill('http://new-host:8090///');
  await page.locator('.configForm button[type="submit"]').click();
  await expect(errorElement).toBeHidden();
  await expect(input).toHaveAttribute('aria-invalid', 'false');
  await expect.poll(async () => (await configState(page)).processed.length).toBe(1);
  state = await configState(page);
  expect(state.updates).toEqual([
    {
      pluginId: '7c4f3e0a-2b8d-4d6c-9c69-1e8a5d2f6b41',
      EnhanciaUrl: 'http://new-host:8090',
    },
  ]);
  expect(state.config).toEqual({ EnhanciaUrl: 'http://new-host:8090' });
  expect(state.loadingShown).toBe(state.loadingHidden);
  expect(state.alertCalls).toEqual([]);
});

test('Jellyfin plugin config page shows load/save errors and always hides loading', async ({
  page,
}) => {
  await openConfigPage(page, 'http://existing:8090');
  const input = page.locator('#enhanciaUrl');
  const errorElement = page.locator('#enhanciaUrlError');
  await expect(input).toHaveValue('http://existing:8090');
  await expect(errorElement).toBeHidden();

  await page.evaluate(() => {
    const state = (
      window as unknown as {
        __configState: { loadReject: string | null; updateReject: string | null };
      }
    ).__configState;
    state.loadReject = 'load failed';
  });
  await page.evaluate(() => {
    document
      .querySelector('.configPage')
      ?.dispatchEvent(new Event('pageshow'));
  });
  await expect(errorElement).toBeVisible();
  await expect(errorElement).toHaveText('Could not load Enhancia settings.');
  let state = await configState(page);
  expect(state.loadingShown).toBe(state.loadingHidden);

  await page.evaluate(() => {
    const current = (
      window as unknown as {
        __configState: { loadReject: string | null; updateReject: string | null };
      }
    ).__configState;
    current.loadReject = null;
    current.updateReject = 'save failed';
  });
  await input.fill('http://new-host:8090');
  await page.locator('.configForm button[type="submit"]').click();
  await expect(errorElement).toBeVisible();
  await expect(errorElement).toHaveText('save failed');
  state = await configState(page);
  expect(state.updates).toEqual([]);
  expect(state.processed).toEqual([]);
  expect(state.loadingShown).toBe(state.loadingHidden);

  await page.evaluate(() => {
    const current = (
      window as unknown as {
        __configState: { loadReject: string | null; updateReject: string | null };
      }
    ).__configState;
    current.updateReject = null;
  });
  await page.locator('.configForm button[type="submit"]').click();
  await expect.poll(async () => (await configState(page)).processed.length).toBe(1);
  await expect(errorElement).toBeHidden();
  state = await configState(page);
  expect(state.loadingShown).toBe(state.loadingHidden);
});
