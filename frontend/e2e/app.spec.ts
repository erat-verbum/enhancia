import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';

async function nav(page: Page, label: 'Jobs' | 'Media' | 'Setup') {
  await page.locator('.nav-button').filter({ hasText: label }).click();
}

async function openMediaTab(page: Page, name: 'Library' | 'Review') {
  await nav(page, 'Media');
  await page.getByRole('tab', { name: new RegExp(`^${name}`) }).click();
}

async function openSetupTab(page: Page, name: 'Pipelines' | 'Schedule & Workers') {
  await nav(page, 'Setup');
  await page.getByRole('tab', { name: new RegExp(`^${name}`) }).click();
}

async function openApp(page: Page) {
  await page.goto('/');
  await expect(page.locator('.sidebar')).toBeVisible();
  await expect(page.locator('.topbar')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Jobs', exact: true })).toBeVisible();
  await expect(page).toHaveURL(/#\/work$/);
}

async function waitForAllTerminal(page: Page) {
  await expect
    .poll(async () => {
      const response = await page.request.get('/api/state');
      const state = await response.json();
      return state.items.filter((item: { status: string }) =>
        ['queued', 'running', 'preempted', 'waiting_schedule', 'paused', 'downloading'].includes(
          item.status,
        ),
      ).length;
    }, { timeout: 20_000 })
    .toBe(0);
}

test('pipeline editing: create, validate options, save, reload', async ({ page }) => {
  await openApp(page);
  await openSetupTab(page, 'Pipelines');
  await expect(page).toHaveURL(/#\/setup\/pipelines\/[^/?]+/);
  await page.getByRole('button', { name: '+ New pipeline' }).click();
  await expect(page).toHaveURL(/#\/setup\/pipelines\/new$/);
  await page.getByPlaceholder('e.g. Upscale 4x').fill('E2E Pipeline');
  await page.getByPlaceholder('e.g. DVD Restoration').fill('E2E Display');
  await expect(page.getByText('No stages yet')).toBeVisible();

  // Adding a FlashVSR+ stage requires its mode option; the backend rejects missing required options.
  await page.locator('.add-stage-row select').selectOption('flashvsrplus');
  await page.getByRole('button', { name: 'Add stage' }).click();
  await expect(page.getByText('Time-window restricted')).toHaveCount(0);
  await expect(page.locator('.editor-save-bar')).toContainText('Unsaved changes');
  await page.getByRole('button', { name: 'Create pipeline' }).click();
  await expect(page.getByText('option \'mode\' is required for flashvsrplus')).toBeVisible();

  await page.locator('.options-grid .option-field select').first().selectOption('4x');
  let releaseCreate!: () => void;
  const createReleased = new Promise<void>((resolve) => (releaseCreate = resolve));
  let createIntercepted!: () => void;
  const createRequested = new Promise<void>((resolve) => (createIntercepted = resolve));
  const createHandler = async (route: import('@playwright/test').Route) => {
    if (route.request().method() === 'POST') {
      createIntercepted();
      await createReleased;
    }
    await route.continue();
  };
  await page.route('**/api/pipelines', createHandler);
  try {
    await page.getByRole('button', { name: 'Create pipeline' }).click();
    await createRequested;
    await expect(page.getByPlaceholder('e.g. Upscale 4x')).toBeDisabled();
    await expect(page.getByPlaceholder('e.g. DVD Restoration')).toBeDisabled();
    releaseCreate();
    await expect(page.getByText('Pipeline created.')).toBeVisible();
  } finally {
    releaseCreate();
    await page.unroute('**/api/pipelines', createHandler);
  }
  await expect(page.locator('.editor-save-bar')).not.toContainText('Unsaved changes');
  await expect(page).toHaveURL(/#\/setup\/pipelines\/[^/?]+/);
  const createdItem = page.locator('.side-list .side-item').filter({ hasText: 'E2E Display' });
  await expect(createdItem).toBeVisible();
  await expect(createdItem.locator('.stage-pill')).toContainText('1 stage');

  // Edit the template and save: reorder/add a stage.
  await page.locator('.add-stage-row select').selectOption('subtitleconverter');
  await page.getByRole('button', { name: 'Add stage' }).click();
  await page.getByRole('button', { name: 'Save changes' }).click();
  await expect(page.getByText('Pipeline saved.')).toBeVisible();

  // Identity fields lock while a save request is in flight.
  let releaseSave!: () => void;
  const saveReleased = new Promise<void>((resolve) => (releaseSave = resolve));
  let saveIntercepted!: () => void;
  const saveRequested = new Promise<void>((resolve) => (saveIntercepted = resolve));
  const lockHandler = async (route: import('@playwright/test').Route) => {
    if (route.request().method() === 'PUT') {
      saveIntercepted();
      await saveReleased;
    }
    await route.continue();
  };
  await page.route('**/api/pipelines/*', lockHandler);
  try {
    await page.getByPlaceholder('e.g. Upscale 4x').fill('E2E Pipeline Locked');
    await page.getByRole('button', { name: 'Save changes' }).click();
    await saveRequested;
    await expect(page.getByPlaceholder('e.g. Upscale 4x')).toBeDisabled();
    await expect(page.getByPlaceholder('e.g. DVD Restoration')).toBeDisabled();
    releaseSave();
    await expect(page.getByText('Pipeline saved.')).toBeVisible();
    await expect(page.locator('.editor-save-bar')).not.toContainText('Unsaved changes');
  } finally {
    releaseSave();
    await page.unroute('**/api/pipelines/*', lockHandler);
  }

  await waitForAllTerminal(page);
  await page.reload();
  await expect(page.locator('.sidebar')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Setup', exact: true })).toBeVisible();
  await expect(createdItem).toBeVisible();
  await expect(createdItem.locator('.stage-pill')).toContainText('2 stages');
  await createdItem.click();
  await expect(page.locator('.stage-card')).toHaveCount(2);
});

test('hash routes preserve setup, media tabs and library selection across reload/back', async ({ page }) => {
  const sample = fs.readFileSync(
    path.resolve(process.env.E2E_ROOT ?? '/tmp/opencode/enhancia-e2e-root', 'library/sample.mkv'),
  );
  const uploaded = await page.request.post('/api/library/uploads?filename=route-dir.mkv', {
    headers: { 'Content-Type': 'application/octet-stream' },
    data: sample,
  });
  expect(uploaded.status()).toBe(201);
  await openApp(page);
  await expect(page.locator('.topbar-status')).toContainText('Schedule:');
  await expect(page.locator('.sidebar .nav-button')).toHaveCount(3);

  await openSetupTab(page, 'Pipelines');
  await expect(page).toHaveURL(/#\/setup\/pipelines\/[^/?]+/);
  const firstPipeline = page.locator('.side-list .side-item').first();
  await firstPipeline.click();
  await expect(page).toHaveURL(/#\/setup\/pipelines\/[^/?]+/);
  const pipelineName = (await firstPipeline.locator('strong').textContent()) ?? '';
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Setup', exact: true })).toBeVisible();
  await expect(page.getByRole('tab', { name: /^Pipelines/ })).toHaveAttribute(
    'aria-selected',
    'true',
  );
  await expect(page.getByPlaceholder('e.g. Upscale 4x')).toHaveValue(pipelineName);

  await page.getByRole('tab', { name: /^Schedule & Workers/ }).click();
  await expect(page).toHaveURL(/#\/setup\/settings$/);
  await expect(page.getByRole('tab', { name: /^Schedule & Workers/ })).toHaveAttribute(
    'aria-selected',
    'true',
  );
  await page.goBack();
  await expect(page).toHaveURL(/#\/setup\/pipelines\/[^/?]+/);
  await expect(page.getByRole('tab', { name: /^Pipelines/ })).toHaveAttribute(
    'aria-selected',
    'true',
  );
  await page.goForward();
  await expect(page).toHaveURL(/#\/setup\/settings$/);

  await openMediaTab(page, 'Library');
  await expect(page).toHaveURL(/#\/media\/library$/);
  const picker = page.locator('.library-picker');
  await picker.getByText('sample.mkv', { exact: false }).click();
  await expect(page).toHaveURL(/#\/media\/library\?file=sample\.mkv/);
  await expect(page.locator('.library-detail-panel')).toContainText('sample.mkv');
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Media', exact: true })).toBeVisible();
  await expect(page.getByRole('tab', { name: /^Library/ })).toHaveAttribute(
    'aria-selected',
    'true',
  );
  await expect(page.locator('.library-detail-panel')).toContainText('sample.mkv');
  await picker.locator('.library-entry.directory').filter({ hasText: 'uploads' }).click();
  await expect(page).toHaveURL(/#\/media\/library\?path=uploads/);
  await expect(page.locator('.library-picker .library-path')).toHaveText('/uploads');

  await openMediaTab(page, 'Review');
  await expect(page).toHaveURL(/#\/media\/review$/);
  await expect(page.getByRole('tab', { name: /^Review/ })).toHaveAttribute(
    'aria-selected',
    'true',
  );
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Media', exact: true })).toBeVisible();
  await expect(page.getByRole('tab', { name: /^Review/ })).toHaveAttribute(
    'aria-selected',
    'true',
  );
  await page.goBack();
  await expect(page).toHaveURL(/#\/media\/library\?path=uploads/);
  await expect(page.getByRole('tab', { name: /^Library/ })).toHaveAttribute(
    'aria-selected',
    'true',
  );
  await expect(page.locator('.library-picker .library-path')).toHaveText('/uploads');
  await page.goForward();
  await expect(page).toHaveURL(/#\/media\/review$/);
});

test('add local items, reorder queued items, promote and complete', async ({ page }) => {
  await openApp(page);
  const pipelineResponse = await page.request.get('/api/state');
  const state = await pipelineResponse.json();
  const pipeline = state.pipelines.find((p: { technical_name: string }) => p.technical_name === 'Upscale');
  expect(pipeline).toBeTruthy();

  // Add one item through the UI, then add three more through the API for queue depth.
  await openMediaTab(page, 'Library');
  await page.locator('.library-picker').getByText('sample.mkv').click();
  await expect(page.locator('.library-detail-panel')).toContainText('sample.mkv');
  await page.locator('.library-detail-panel').getByRole('button', { name: 'Start full run' }).click();
  const composer = page.locator('.work-composer-modal');
  await expect(composer).toBeVisible();
  await expect(composer.locator('.selected-source')).toContainText('sample.mkv');
  await composer.getByRole('button', { name: 'Start full run' }).click();
  await expect(composer).toHaveCount(0);
  await expect(page).toHaveURL(/#\/work$/);

  await page.evaluate(async (pipelineId) => {
    const sources = ['second.mkv', 'sample.mkv', 'second.mkv'];
    for (const path of sources) {
      await fetch('/api/items', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          source: { type: 'local', path },
          pipeline_id: pipelineId,
          queue: 'normal',
        }),
      });
    }
  }, pipeline.id);

  await expect(page.locator('.normal-lane .queue-card')).toHaveCount(4);

  // Promote the last queued card to priority using its action menu.
  const normalCards = page.locator('.normal-lane .queue-card');
  await expect(normalCards).toHaveCount(4);
  const lastCard = normalCards.nth(3);
  const lastLabel = (await lastCard.locator('.row-title').textContent()) ?? '';
  await lastCard.getByRole('button', { name: `Actions for ${lastLabel}` }).click();
  await lastCard.getByRole('menuitem', { name: 'Move to Priority queue' }).click();
  await expect(page.locator('.priority-lane .queue-card')).toHaveCount(1);
  await expect(page.locator('.priority-lane .queue-card').first()).toContainText(lastLabel);

  // Drag a queued card to a new position within the normal lane (native HTML5 drag and drop).
  const beforeIds = await page.evaluate(async () => {
    const state = await (await fetch('/api/state')).json();
    return state.items
      .filter((i: { kind: string; status: string; queue: string }) => i.kind === 'full' && i.queue === 'normal' && i.status === 'queued')
      .sort((a: { position: number }, b: { position: number }) => a.position - b.position)
      .map((i: { id: string }) => i.id);
  });
  const queuedCards = page.locator('.normal-lane .queue-card[draggable="true"]');
  await expect(queuedCards).toHaveCount(beforeIds.length);
  if (beforeIds.length >= 2) {
    const draggedId = beforeIds[beforeIds.length - 1];
    await queuedCards
      .nth(beforeIds.length - 1)
      .dragTo(queuedCards.nth(0), { targetPosition: { x: 20, y: 4 } });
    await expect
      .poll(async () => {
        return await page.evaluate(async () => {
          const state = await (await fetch('/api/state')).json();
          return state.items
            .filter((i: { kind: string; status: string; queue: string }) => i.kind === 'full' && i.queue === 'normal' && i.status === 'queued')
            .sort((a: { position: number }, b: { position: number }) => a.position - b.position)
            .map((i: { id: string }) => i.id)
            .join('|');
        });
      })
      .toContain(`${draggedId}|`);
  }

  await waitForAllTerminal(page);
  // Work shows history below the active lanes without switching tabs.
  const completedCard = page.locator('.history-card').filter({ hasText: 'Completed' }).first();
  await expect(completedCard).toBeVisible();
  await expect(completedCard.locator('.history-paths')).toBeVisible();

  // History card opens the shared drawer; actions live in a compact menu.
  await completedCard.locator('.history-open').click();
  const historyDrawer = page.locator('.inspector-drawer');
  await expect(historyDrawer).toBeVisible();
  await expect(page).toHaveURL(/item=item_/);
  await expect(historyDrawer).toContainText('Pipeline used for');
  await page.keyboard.press('Escape');
  await expect(historyDrawer).toHaveCount(0);
  await expect(page).not.toHaveURL(/item=/);

  const historyLabel = (await completedCard.locator('.row-title').textContent()) ?? '';
  const historyMenuButton = completedCard.getByRole('button', {
    name: `Actions for ${historyLabel}`,
  });
  await historyMenuButton.click();
  await expect(completedCard.locator('.action-menu-panel')).toBeVisible();
  const compareMenuItem = completedCard.getByRole('menuitem', { name: 'Compare', exact: true });
  await expect(compareMenuItem).toBeVisible();
  await expect(compareMenuItem).toBeFocused();
  await expect(
    completedCard.getByRole('menuitem', { name: 'Re-run · Normal queue' }),
  ).toBeVisible();
  await expect(
    completedCard.getByRole('menuitem', { name: 'Re-run · Priority queue' }),
  ).toBeVisible();
  await expect(completedCard.getByRole('menuitem', { name: 'Delete job' })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(completedCard.locator('.action-menu-panel')).toHaveCount(0);
  await expect(historyMenuButton).toBeFocused();
});

test('preview session renders a candidate and slider comparison opens', async ({ page }) => {
  await openApp(page);
  await openMediaTab(page, 'Review');
  await expect(page).toHaveURL(/#\/media\/review$/);
  await page.getByRole('button', { name: '+ Create preview session' }).click();
  const composer = page.locator('.work-composer-modal');
  await expect(composer).toBeVisible();
  await expect(composer.locator('.work-mode button.active')).toHaveText('Preview');
  await composer.locator('.library-picker').getByText('sample.mkv').click();
  await expect(composer.locator('.library-picker .library-entry.selected')).toBeVisible();
  await expect(composer.locator('.selected-source')).toContainText('sample.mkv');
  const durationInput = composer.getByLabel('Clip duration');
  await durationInput.fill('1');
  await durationInput.blur();
  await composer.getByRole('button', { name: 'Create preview session' }).click();
  await expect(composer).toHaveCount(0);
  await expect(page.getByText('Preview session created.')).toBeVisible();
  await expect(page.locator('.preview-render-row')).toHaveCount(1);
  await expect(page.locator('.preview-render-row .badge')).toHaveText('Completed', { timeout: 15_000 });
  await expect(page.locator('.review-viewer video')).toBeVisible({ timeout: 20_000 });
  await expect(page).toHaveURL(/#\/media\/review\?session=prev_/);

  // A bare review URL auto-selects the available session and survives reload.
  await page.goto('/#/media/review');
  await expect(page.getByRole('heading', { name: 'Media', exact: true })).toBeVisible();
  await expect(page.locator('.preview-render-row .badge')).toHaveText('Completed', { timeout: 15_000 });
  await expect(page).toHaveURL(/#\/media\/review\?session=prev_/);
  await expect(page.locator('.review-viewer video')).toBeVisible({ timeout: 20_000 });

  const renderRow = page.locator('.preview-render-row').first();
  const pipelineLink = renderRow.locator('.pipeline-link');
  await expect(pipelineLink).toHaveText('Upscale');
  await pipelineLink.click();
  const pipelineModal = page.locator('.pipeline-inspect-modal');
  await expect(pipelineModal).toBeVisible();
  await expect(pipelineModal).toContainText('Pipeline used for Candidate 1');
  await expect(pipelineModal).toContainText('Stage 1: RealViformer');
  await expect(pipelineModal).toContainText('Mode');
  await page.keyboard.press('Escape');
  await expect(pipelineModal).toHaveCount(0);

  const compareButton = page
    .locator('.review-stage-head')
    .getByRole('button', { name: 'Compare', exact: true });
  await expect(compareButton).toBeEnabled();
  await compareButton.click();

  const proxyPosts: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/api/proxies')) {
      proxyPosts.push(request.postData() ?? '');
    }
  });
  const modal = page.locator('.compare-modal');
  await expect(modal).toBeVisible();
  const compareChoices = modal.locator('.compare-choices select');
  await expect(compareChoices).toHaveCount(2);
  await expect(compareChoices.nth(0).locator('option:checked')).toContainText('Source @');
  await expect(compareChoices.nth(1).locator('option:checked')).toContainText('Upscale');
  const previewChoiceValue = await compareChoices
    .nth(1)
    .locator('option', { hasText: 'Preview render: Candidate 1 — Upscale' })
    .getAttribute('value');
  expect(previewChoiceValue).toBeTruthy();
  const canvas = modal.locator('canvas');
  await expect(canvas).toBeVisible();
  await expect(modal.locator('.canvas-overlay')).toHaveCount(0, { timeout: 20_000 });
  const frameBrightness = async () =>
    canvas.evaluate((element: HTMLCanvasElement) => {
      const ctx = element.getContext('2d');
      if (!ctx) return 0;
      const data = ctx.getImageData(0, 0, element.width, element.height).data;
      let sum = 0;
      let count = 0;
      for (let i = 0; i < data.length; i += 400) {
        sum += data[i] + data[i + 1] + data[i + 2];
        count += 3;
      }
      return count ? sum / count : 0;
    });
  const baselineBrightness = await frameBrightness();
  expect(baselineBrightness).toBeGreaterThan(20);

  // Hold the next proxy stream so the old video is torn down while the new one loads.
  // The canvas must keep showing the previous frame instead of clearing to black.
  let releaseProxy!: () => void;
  const proxyRelease = new Promise<void>((resolve) => (releaseProxy = resolve));
  let proxyRequested!: () => void;
  const requestedProxy = new Promise<void>((resolve) => (proxyRequested = resolve));
  let holdProxyGet = true;
  const proxyRoute = async (route: import('@playwright/test').Route) => {
    if (route.request().method() === 'GET' && holdProxyGet) {
      holdProxyGet = false;
      proxyRequested();
      await proxyRelease;
    }
    await route.continue();
  };
  const proxyUrlPattern = /\/api\/proxies\/[0-9a-f]{24}$/;
  await page.route(proxyUrlPattern, proxyRoute);
  try {
    if (previewChoiceValue) {
      await compareChoices.nth(0).selectOption(previewChoiceValue);
    }
    await requestedProxy;
    await expect(modal.locator('.canvas-overlay')).toBeVisible();
    const loadingBrightness = await frameBrightness();
    expect(loadingBrightness).toBeGreaterThan(Math.min(20, baselineBrightness - 10));
    releaseProxy();
    await expect(modal.locator('.canvas-overlay')).toHaveCount(0, { timeout: 20_000 });
  } finally {
    releaseProxy();
    await page.unroute(proxyUrlPattern, proxyRoute);
  }
  await expect(compareChoices.nth(0).locator('option:checked')).toContainText('Upscale');
  await expect(compareChoices.nth(1).locator('option:checked')).toContainText('Source @');

  // Drag the divider across the canvas: label position is on the canvas, so just verify the
  // pointer interaction works without errors and playback controls respond.
  const box = await canvas.boundingBox();
  if (box) {
    await page.mouse.move(box.x + box.width * 0.3, box.y + box.height * 0.5);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * 0.7, box.y + box.height * 0.5, { steps: 5 });
    await page.mouse.up();
  }
  await modal.getByRole('button', { name: 'Frame ⏵' }).click();
  await modal.getByRole('button', { name: '⏴ Frame' }).click();
  const dividerBefore = await canvas.getAttribute('data-divider');
  expect(dividerBefore).not.toBe('0.500');
  const loopButton = modal.getByRole('button', { name: /Loop/ });
  await expect(loopButton).toHaveAttribute('aria-pressed', 'false');
  await loopButton.click();
  await expect(loopButton).toHaveAttribute('aria-pressed', 'true');
  const videoEl = modal.locator('video.compare-video');
  const zoomSlider = modal.getByRole('slider', { name: 'Zoom' });
  await modal.getByRole('button', { name: /Pan/ }).click();
  if (box) {
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.wheel(0, -200);
  }
  await expect.poll(() => zoomSlider.inputValue()).not.toBe('1');
  await zoomSlider.fill('2');
  const audioSelect = modal.locator('.compare-controls select').last();
  await audioSelect.selectOption('output');
  await expect(modal.locator('.canvas-overlay')).toHaveCount(0, { timeout: 20_000 });
  const seekSlider = modal.getByRole('slider', { name: 'Seek timeline' });
  await seekSlider.evaluate((input: HTMLInputElement) => {
    input.value = '0.5';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  });
  const soughtValue = await seekSlider.inputValue();
  expect(Number(soughtValue)).toBeGreaterThan(0.3);
  const srcBeforeSwitch = await videoEl.getAttribute('src');
  if (previewChoiceValue) {
    await compareChoices.nth(1).selectOption(previewChoiceValue);
  }
  await expect
    .poll(() => videoEl.getAttribute('src'))
    .not.toBe(srcBeforeSwitch);
  await expect(modal.locator('.canvas-overlay')).toHaveCount(0, { timeout: 20_000 });
  await expect(zoomSlider).toHaveValue('2');
  await expect(seekSlider).toHaveValue(soughtValue);
  await expect(loopButton).toHaveAttribute('aria-pressed', 'true');
  await expect(audioSelect).toHaveValue('output');
  await expect(canvas).toHaveAttribute('data-divider', dividerBefore ?? '');
  await modal.getByRole('button', { name: '▶ Play' }).click();
  await expect.poll(() => videoEl.evaluate((video: HTMLVideoElement) => !video.paused)).toBe(true);
  const srcBeforePlaySwitch = await videoEl.getAttribute('src');
  const postsBeforePlaySwitch = proxyPosts.length;
  if (previewChoiceValue) {
    await compareChoices.nth(0).selectOption(previewChoiceValue);
  }
  await expect
    .poll(() => videoEl.getAttribute('src'))
    .not.toBe(srcBeforePlaySwitch);
  await expect(modal.locator('.canvas-overlay')).toHaveCount(0, { timeout: 20_000 });
  await expect.poll(() => videoEl.evaluate((video: HTMLVideoElement) => !video.paused)).toBe(true);
  // After switching mid-playback with loop enabled, the loop must wrap to the clip start.
  await expect
    .poll(() =>
      proxyPosts
        .slice(postsBeforePlaySwitch)
        .some((body) => (JSON.parse(body) as { timestamp?: number }).timestamp === 0),
    )
    .toBe(true);

  // Side changes/swap are reflected in the URL and survive reload/back/forward.
  await expect(page).toHaveURL(/cmp_l=/);
  await expect(page).toHaveURL(/cmp_r=/);
  const leftSelectionBeforeReload = (
    await compareChoices.nth(0).locator('option:checked').textContent()
  )?.trim();
  const rightSelectionBeforeReload = (
    await compareChoices.nth(1).locator('option:checked').textContent()
  )?.trim();
  await page.reload();
  await expect(modal).toBeVisible();
  await expect(modal.locator('.canvas-overlay')).toHaveCount(0, { timeout: 20_000 });
  const reloadedChoices = modal.locator('.compare-choices select');
  await expect(reloadedChoices.nth(0).locator('option:checked')).toHaveText(
    leftSelectionBeforeReload ?? '',
  );
  await expect(reloadedChoices.nth(1).locator('option:checked')).toHaveText(
    rightSelectionBeforeReload ?? '',
  );

  await modal.getByTitle('Swap left and right').click();
  await expect(reloadedChoices.nth(0).locator('option:checked')).toHaveText(
    rightSelectionBeforeReload ?? '',
  );
  await expect(reloadedChoices.nth(1).locator('option:checked')).toHaveText(
    leftSelectionBeforeReload ?? '',
  );
  await page.goBack();
  await expect(modal).toBeVisible();
  await expect(modal.locator('.compare-choices select').nth(0).locator('option:checked')).toHaveText(
    leftSelectionBeforeReload ?? '',
  );
  await page.goForward();
  await expect(modal).toBeVisible();
  await expect(modal.locator('.compare-choices select').nth(0).locator('option:checked')).toHaveText(
    rightSelectionBeforeReload ?? '',
  );

  // Focus is on a control inside the modal; Escape must still close it.
  await page.keyboard.press('Escape');
  await expect(modal).toHaveCount(0);

  // Delete the session removes its preview records and files.
  page.once('dialog', (dialog) => dialog.accept());
  await page.getByRole('button', { name: 'Delete preview session' }).click();
  await expect(page.getByText('Preview session deleted.')).toBeVisible();
});

test('pipeline save response does not overwrite another selected pipeline', async ({ page }) => {
  await openApp(page);
  await openSetupTab(page, 'Pipelines');
  const state = await (await page.request.get('/api/state')).json();
  const first = state.pipelines.find((p: { technical_name: string }) => p.technical_name === 'Upscale');
  const second = state.pipelines.find(
    (p: { technical_name: string }) => p.technical_name === 'Convert and Upscale',
  );
  expect(first && second).toBeTruthy();
  const nameInput = page.getByPlaceholder('e.g. Upscale 4x');
  const pipelineButton = (name: string) =>
    page
      .locator('.side-list .side-item')
      .filter({ has: page.locator('strong', { hasText: new RegExp(`^${name}$`) }) });
  await pipelineButton(first.technical_name).click();
  await expect(nameInput).toHaveValue(first.technical_name);

  let interceptedResolve!: () => void;
  const intercepted = new Promise<void>((resolve) => (interceptedResolve = resolve));
  let releaseResolve!: () => void;
  const release = new Promise<void>((resolve) => (releaseResolve = resolve));
  const handler = async (route: import('@playwright/test').Route) => {
    if (route.request().method() === 'PUT') {
      interceptedResolve();
      await release;
    }
    await route.continue();
  };
  await page.route('**/api/pipelines/*', handler);
  try {
    await page.getByRole('button', { name: 'Save changes' }).click();
    await intercepted;
    await pipelineButton(second.technical_name).click();
    await expect(nameInput).toHaveValue(second.technical_name);
    releaseResolve();
    await page.waitForTimeout(200);
    await expect(nameInput).toHaveValue(second.technical_name);
  } finally {
    releaseResolve();
    await page.unroute('**/api/pipelines/*', handler);
  }
});

test('editing an item pipeline keeps its displayed custom output filename', async ({ page }) => {
  await openApp(page);
  const state = await (await page.request.get('/api/state')).json();
  const base = state.pipelines.find((p: { technical_name: string }) => p.technical_name === 'Upscale');
  expect(base).toBeTruthy();
  const targetResponse = await page.request.post('/api/pipelines', {
    data: { technical_name: 'Review Target', stages: [{ worker: 'realviformer', options: {} }] },
  });
  expect(targetResponse.status()).toBe(201);
  const target = await targetResponse.json();

  for (const [index, outputName] of ['block1.mkv', 'block2.mkv'].entries()) {
    const response = await page.request.post('/api/items', {
      data: {
        source: { type: 'local', path: 'sample.mkv' },
        pipeline_id: base.id,
        queue: 'normal',
        output_name: outputName,
      },
    });
    expect(response.status()).toBe(201);
    expect(index).toBeLessThan(2);
  }
  const itemResponse = await page.request.post('/api/items', {
    data: {
      source: { type: 'local', path: 'sample.mkv' },
      pipeline_id: base.id,
      queue: 'normal',
      output_name: 'special.mkv',
    },
  });
  expect(itemResponse.status()).toBe(201);
  const item = await itemResponse.json();

  const card = page.locator(`.queue-card[data-item-id="${item.id}"]`);
  await expect(card).toBeVisible();
  const label = (await card.locator('.row-title').textContent()) ?? '';
  await card.getByRole('button', { name: `Actions for ${label}` }).click();
  await card.getByRole('menuitem', { name: 'Edit', exact: true }).click();
  const drawer = page.locator('.inspector-drawer');
  await expect(drawer).toBeVisible();
  await drawer.locator('select').first().selectOption(target.id);
  let discardPromptSeen = false;
  page.once('dialog', async (dialog) => {
    discardPromptSeen = true;
    await dialog.dismiss();
  });
  await page.keyboard.press('Escape');
  await expect.poll(() => discardPromptSeen).toBe(true);
  await expect(drawer).toBeVisible();
  await drawer.getByRole('button', { name: 'Save job' }).click();
  await expect(drawer).toHaveCount(0);

  const updated = await page.evaluate(async (id) => {
    const current = await (await fetch('/api/state')).json();
    return current.items.find((entry: { id: string }) => entry.id === id);
  }, item.id);
  expect(updated.pipeline_slug).toBe(target.slug);
  expect(updated.output_relpath).toBe(`outputs/${target.slug}/special.mkv`);
  await waitForAllTerminal(page);
});

test('Jobs shows active lanes, sidebar badge and opens the URL-backed inspector drawer', async ({ page }) => {
  const state = await (await page.request.get('/api/state')).json();
  const pipeline = state.pipelines.find((entry: { technical_name: string }) => entry.technical_name === 'Upscale');
  expect(pipeline).toBeTruthy();
  for (const [index, source] of ['sample.mkv', 'second.mkv', 'sample.mkv'].entries()) {
    const created = await page.request.post('/api/items', {
      data: {
        source: { type: 'local', path: source },
        pipeline_id: pipeline.id,
        queue: 'normal',
        output_name: `now-work-${index + 1}.mkv`,
      },
    });
    expect(created.status()).toBe(201);
  }
  await openApp(page);
  const laneCards = page.locator('.normal-lane .queue-card');
  await expect(laneCards.first()).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('.priority-lane')).toBeVisible();
  await expect(page.locator('.preview-lane')).toBeVisible();
  await expect(page.locator('.normal-lane .lane-empty')).toHaveCount(0);
  await expect(page.getByText('All quiet')).toHaveCount(0);
  await expect(page.locator('.topbar-status')).toContainText(/[1-9]\d* active/);
  const activeChip = page.locator('.topbar-status').getByRole('button', { name: /\d+ active/ });
  await expect(activeChip).toContainText(/[1-9]\d* active/);
  const workBadge = page
    .locator('.sidebar .nav-button')
    .filter({ hasText: 'Jobs' })
    .locator('.nav-count');
  await expect(workBadge).toHaveText(/[1-9]\d*/);

  // The active-jobs chip navigates back to Jobs from another surface.
  await nav(page, 'Media');
  await expect(page.getByRole('heading', { name: 'Media', exact: true })).toBeVisible();
  await activeChip.click();
  await expect(page).toHaveURL(/#\/work$/);
  await expect(page.getByRole('heading', { name: 'Jobs', exact: true })).toBeVisible();

  const card = page.locator('.normal-lane .queue-card').first();
  await expect(card).toBeVisible();
  await card.locator('.work-row-open').click();
  const drawer = page.locator('.inspector-drawer');
  await expect(drawer).toBeVisible();
  await expect(drawer).toContainText('Pipeline used for');
  await expect(page).toHaveURL(/item=item_/);
  await page.keyboard.press('Escape');
  await expect(drawer).toHaveCount(0);
  await expect(page).not.toHaveURL(/item=/);
  await waitForAllTerminal(page);
});

test('topbar status popovers show schedule and worker details', async ({ page }) => {
  await openApp(page);
  const scheduleChip = page.locator('.topbar-status').getByRole('button', { name: /^Schedule:/ });
  await expect(scheduleChip).toContainText('Schedule:');
  await scheduleChip.click();
  const scheduleDialog = page.getByRole('dialog', { name: 'Schedule status' });
  await expect(scheduleDialog).toBeVisible();
  await expect(scheduleDialog).toContainText('Normal-queue stages follow the windows');
  await expect(scheduleDialog.getByRole('button', { name: 'Schedule settings' })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(scheduleDialog).toHaveCount(0);

  await scheduleChip.click();
  await expect(scheduleDialog).toBeVisible();
  await page.locator('.brand').click();
  await expect(scheduleDialog).toHaveCount(0);

  const workersChip = page
    .locator('.topbar-status')
    .getByRole('button', { name: /^Workers \d+\/\d+/ });
  await workersChip.click();
  const workersDialog = page.getByRole('dialog', { name: 'Worker status' });
  await expect(workersDialog).toBeVisible();
  await expect(workersDialog.locator('.popover-worker')).toHaveCount(3);
  await expect(workersDialog).toContainText('Workers');
  await workersDialog.getByRole('button', { name: 'Worker settings' }).click();
  await expect(workersDialog).toHaveCount(0);
  await expect(page).toHaveURL(/#\/setup\/settings$/);
  await expect(page.getByRole('heading', { name: 'Setup', exact: true })).toBeVisible();
  await expect(page.getByRole('tab', { name: /^Schedule & Workers/ })).toHaveAttribute(
    'aria-selected',
    'true',
  );
});

test('topbar New job and library actions open prefilled job composer', async ({ page }) => {
  await openApp(page);
  await page.getByRole('button', { name: 'New job', exact: true }).click();
  await expect(page).toHaveURL(/#\/work\?newJob=1/);
  const composer = page.locator('.work-composer-modal');
  await expect(composer).toBeVisible();
  await expect(composer.locator('.work-mode button.active')).toHaveText('Full run');
  await composer.getByRole('button', { name: 'Close new job' }).click();
  await expect(composer).toHaveCount(0);
  await expect(page).not.toHaveURL(/newJob=1/);
  await expect(page.locator('.new-trigger')).toBeFocused();

  await openMediaTab(page, 'Library');
  const picker = page.locator('.library-picker');
  await picker.getByText('sample.mkv', { exact: false }).click();
  const detailPanel = page.locator('.library-detail-panel');
  await expect(detailPanel).toContainText('sample.mkv');
  await detailPanel.getByRole('button', { name: 'Preview', exact: true }).click();
  await expect(page).toHaveURL(/#\/media\/review\?newPreview=1/);
  await expect(page).toHaveURL(/previewSource=sample\.mkv/);
  await expect(composer).toBeVisible();
  await expect(composer.locator('.work-mode button.active')).toHaveText('Preview');
  await expect(composer.locator('.library-picker')).toBeVisible();
  await expect(composer.locator('.selected-source')).toContainText('sample.mkv');
  await composer.getByRole('button', { name: 'Close', exact: true }).click();
  await expect(composer).toHaveCount(0);
  await expect(page).not.toHaveURL(/newPreview=1/);

  // Composer modal state and source prefill survive a reload via the hash route.
  await page.getByRole('tab', { name: /^Library/ }).click();
  await expect(detailPanel).toContainText('sample.mkv');
  await detailPanel.getByRole('button', { name: 'Preview', exact: true }).click();
  await expect(composer).toBeVisible();
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Media', exact: true })).toBeVisible();
  await expect(page.getByRole('tab', { name: /^Review/ })).toHaveAttribute(
    'aria-selected',
    'true',
  );
  await expect(composer).toBeVisible();
  await expect(composer.locator('.work-mode button.active')).toHaveText('Preview');
  await expect(composer.locator('.selected-source')).toContainText('sample.mkv');
  await composer.getByRole('button', { name: 'Close new job' }).click();
  await expect(composer).toHaveCount(0);

  await page.getByRole('tab', { name: /^Library/ }).click();
  await expect(page).toHaveURL(/#\/media\/library/);
  await picker.getByText('sample.mkv', { exact: false }).click();
  await expect(detailPanel).toContainText('sample.mkv');
  await detailPanel.getByRole('button', { name: 'Start full run' }).click();
  await expect(page).toHaveURL(/#\/media\/library\?/);
  await expect(page).toHaveURL(/newJob=1/);
  await expect(page).toHaveURL(/jobSource=sample\.mkv/);
  await expect(composer).toBeVisible();
  await expect(composer.locator('.work-mode button.active')).toHaveText('Full run');
  await expect(composer.locator('.selected-source')).toContainText('sample.mkv');
  await composer.getByRole('button', { name: 'Close new job' }).click();
  await expect(composer).toHaveCount(0);
  await expect(page).not.toHaveURL(/newJob=1/);
});

test('job composer toggles between full run and preview modes', async ({ page }) => {
  await openApp(page);
  await page.getByRole('button', { name: 'New job', exact: true }).click();
  await expect(page).toHaveURL(/#\/work\?newJob=1/);
  const composer = page.locator('.work-composer-modal');
  await expect(composer).toBeVisible();
  await expect(composer.locator('.work-mode button.active')).toBeFocused();
  const modeGroup = composer.locator('.work-mode');
  await expect(modeGroup.locator('button.active')).toHaveText('Full run');
  await expect(
    composer.getByRole('heading', { name: 'Pipeline and queue', exact: true }),
  ).toBeVisible();
  await expect(composer.getByRole('button', { name: 'Start full run' })).toBeVisible();

  await modeGroup.getByRole('button', { name: 'Preview', exact: true }).click();
  await expect(modeGroup.locator('button.active')).toHaveText('Preview');
  await expect(page).toHaveURL(/newPreview=1/);
  await expect(page).not.toHaveURL(/newJob=1/);
  await expect(composer.getByRole('heading', { name: 'Clip range', exact: true })).toBeVisible();
  await expect(composer.getByRole('heading', { name: 'Candidates', exact: true })).toBeVisible();
  await expect(composer.getByRole('button', { name: 'Create preview session' })).toBeVisible();
  await expect(composer.getByRole('button', { name: '+ Pipeline candidate' })).toBeVisible();
  await expect(composer.getByRole('button', { name: '+ Custom candidate' })).toBeVisible();

  // The synced composer mode and source survive a refresh.
  await page.reload();
  await expect(composer).toBeVisible();
  await expect(composer.locator('.work-mode button.active')).toHaveText('Preview');
  await composer.locator('.library-picker').getByText('sample.mkv').click();
  await expect(page).toHaveURL(/previewSource=sample\.mkv/);
  await page.reload();
  await expect(composer).toBeVisible();
  await expect(composer.locator('.work-mode button.active')).toHaveText('Preview');
  await expect(composer.locator('.selected-source')).toContainText('sample.mkv');

  await composer.locator('.work-mode').getByRole('button', { name: 'Full run', exact: true }).click();
  await expect(composer.locator('.work-mode button.active')).toHaveText('Full run');
  await expect(page).toHaveURL(/newJob=1/);
  await expect(page).toHaveURL(/jobSource=sample\.mkv/);
  await expect(composer.getByRole('button', { name: 'Start full run' })).toBeVisible();
  await composer.getByRole('button', { name: 'Close new job' }).click();
  await expect(composer).toHaveCount(0);
  await expect(page).toHaveURL(/#\/work$/);
});

test('library uploads a file into uploads and selects it', async ({ page }) => {
  const sample = fs.readFileSync(
    path.resolve(process.env.E2E_ROOT ?? '/tmp/opencode/enhancia-e2e-root', 'library/sample.mkv'),
  );
  await openApp(page);
  await openMediaTab(page, 'Library');
  await page.locator('.library-upload-input').setInputFiles({
    name: 'library-direct.mkv',
    mimeType: 'video/x-matroska',
    buffer: sample,
  });
  await expect(page.locator('.library-detail-panel')).toContainText('uploads/library-direct.mkv');
  await expect(
    page.locator('.library-picker .library-entry.file.selected'),
  ).toContainText('library-direct.mkv');
  const library = await (await page.request.get('/api/library?path=uploads')).json();
  expect(library.entries.map((entry: { name: string }) => entry.name)).toContain(
    'library-direct.mkv',
  );

  await page.getByLabel('Upload filename (optional)').fill('library-named.mkv');
  await page.locator('.library-upload-input').setInputFiles({
    name: 'ignored-source-name.mkv',
    mimeType: 'video/x-matroska',
    buffer: sample,
  });
  await expect(page.locator('.library-detail-panel')).toContainText('uploads/library-named.mkv');
  const namedLibrary = await (await page.request.get('/api/library?path=uploads')).json();
  const namedEntries = namedLibrary.entries.map((entry: { name: string }) => entry.name);
  expect(namedEntries).toContain('library-named.mkv');
  expect(namedEntries).not.toContain('ignored-source-name.mkv');
});

test('settings form is locked while a save request is in flight', async ({ page }) => {
  await openApp(page);
  await openSetupTab(page, 'Schedule & Workers');
  await expect(page).toHaveURL(/#\/setup\/settings$/);
  await expect(page.getByText('Priority items may bypass time windows')).toHaveCount(0);
  const scheduleToggle = page.getByLabel('Enable time-window schedule');
  await expect(scheduleToggle).not.toBeChecked();
  const timezone = page.locator('input[list="timezone-options"]');
  await expect(timezone).toHaveCount(0);
  await scheduleToggle.check();
  await expect(timezone).toBeVisible();
  // An enabled schedule requires at least one window on save.
  await page.getByRole('button', { name: '+ Add weekly window' }).click();
  await expect(page.locator('.window-row')).toHaveCount(1);
  let interceptedResolve!: () => void;
  const intercepted = new Promise<void>((resolve) => (interceptedResolve = resolve));
  let releaseResolve!: () => void;
  const release = new Promise<void>((resolve) => (releaseResolve = resolve));
  const handler = async (route: import('@playwright/test').Route) => {
    if (route.request().method() === 'PUT') {
      interceptedResolve();
      await release;
    }
    await route.continue();
  };
  await page.route('**/api/settings', handler);
  try {
    await expect(timezone).toBeEnabled();
    await expect(page.locator('.settings-save-bar')).toContainText('Unsaved changes');
    await page.getByRole('button', { name: 'Save settings' }).click();
    await intercepted;
    await expect(timezone).toBeDisabled();
    releaseResolve();
    await expect(page.getByText('Settings saved.')).toBeVisible();
    await expect(timezone).toBeEnabled();
  } finally {
    releaseResolve();
    await page.unroute('**/api/settings', handler);
  }

  // Restore the initial schedule-disabled state with no windows for later tests.
  await page.locator('.window-row button[title="Remove window"]').click();
  await expect(page.locator('.window-row')).toHaveCount(0);
  await scheduleToggle.uncheck();
  await expect(timezone).toHaveCount(0);
  const restoredResponse = page.waitForResponse(
    (response) => response.url().endsWith('/api/settings') && response.request().method() === 'PUT',
  );
  await page.getByRole('button', { name: 'Save settings' }).click();
  await restoredResponse;
  await expect(page.getByText('Settings saved.')).toBeVisible();
  await expect(page.locator('.settings-save-bar')).not.toContainText('Unsaved changes');
  const savedState = await (await page.request.get('/api/state')).json();
  expect(savedState.settings.schedule_enabled).toBe(false);
  expect(savedState.settings.weekly_windows).toEqual([]);
});

test('settings adds and removes weekly and one-off windows', async ({ page }) => {
  await openApp(page);
  await openSetupTab(page, 'Schedule & Workers');
  await expect(page).toHaveURL(/#\/setup\/settings$/);
  const enable = page.getByLabel('Enable time-window schedule');
  await expect(enable).not.toBeChecked();
  await expect(page.locator('.schedule-summary')).toContainText('Schedule disabled');
  await expect(page.getByText('No weekly windows defined.')).toHaveCount(0);
  await expect(page.getByLabel('Skip dates')).toHaveCount(0);

  await enable.check();
  await expect(page.locator('.schedule-summary')).toContainText('No windows defined');
  await expect(page.getByText('No weekly windows defined.')).toBeVisible();
  await expect(page.getByText('No one-off windows defined.')).toBeVisible();
  await expect(page.locator('input[list="timezone-options"]')).toHaveValue('UTC');
  await expect(page.getByLabel('Skip dates')).toBeVisible();

  await page.getByRole('button', { name: '+ Add weekly window' }).click();
  const weeklyRow = page.locator('.window-row');
  await expect(weeklyRow).toHaveCount(1);
  await expect(weeklyRow.locator('input[type="time"]')).toHaveCount(2);
  await expect(weeklyRow.locator('input[type="checkbox"]:checked')).toHaveCount(5);
  await expect(page.locator('.schedule-summary')).toContainText('UTC');
  await expect(page.locator('.settings-save-bar')).toContainText('Unsaved changes');
  await weeklyRow.locator('button[title="Remove window"]').click();
  await expect(weeklyRow).toHaveCount(0);
  await expect(page.getByText('No weekly windows defined.')).toBeVisible();
  await enable.uncheck();
  await expect(page.locator('.schedule-summary')).toContainText('Schedule disabled');
  await expect(page.getByText('No weekly windows defined.')).toHaveCount(0);
  await expect(page.locator('.settings-save-bar')).toContainText('All changes saved');

  await enable.check();
  await expect(page.getByText('No one-off windows defined.')).toBeVisible();
  await page.getByRole('button', { name: '+ Add one-off window' }).click();
  const extraRow = page.locator('.window-row');
  await expect(extraRow).toHaveCount(1);
  await expect(extraRow.locator('input[type="date"]')).toHaveCount(1);
  await expect(extraRow.locator('input[type="time"]')).toHaveCount(2);
  await extraRow.locator('button[title="Remove one-off window"]').click();
  await expect(extraRow).toHaveCount(0);
  await enable.uncheck();
  await expect(page.locator('.settings-save-bar')).toContainText('All changes saved');
});

test('add URL validation rejects an uppercase scheme consistently', async ({ page }) => {
  await openApp(page);
  await page.getByRole('button', { name: 'New job', exact: true }).click();
  const composer = page.locator('.work-composer-modal');
  await expect(composer).toBeVisible();
  await composer.getByRole('button', { name: 'URL', exact: true }).click();
  await composer
    .getByPlaceholder('https://example.com/video or a yt-dlp supported page')
    .fill('HTTPS://example.com/video.mkv');
  await composer.getByRole('button', { name: 'Start full run' }).click();
  await expect(composer.getByText('Enter an http(s) URL.')).toBeVisible();
  const state = await (await page.request.get('/api/state')).json();
  expect(
    state.items.filter((entry: { source_url?: string }) =>
      (entry.source_url ?? '').startsWith('HTTPS'),
    ),
  ).toHaveLength(0);

  await composer
    .getByPlaceholder('https://example.com/video or a yt-dlp supported page')
    .fill('https://example.com/e2e-add-url.mkv');
  await composer.getByLabel(/Source filename/).fill('bad-name.txt');
  await composer.getByRole('button', { name: 'Start full run' }).click();
  await expect(composer.getByText('Source filename must end in .mkv.')).toBeVisible();
  await composer.getByLabel(/Source filename/).fill('e2e-named-url.mkv');
  await composer.getByLabel(/Source filename/).blur();
  await composer.getByRole('button', { name: 'Start full run' }).click();
  await expect(composer).toHaveCount(0);
  await expect(page).toHaveURL(/#\/work$/);
  const after = await (await page.request.get('/api/state')).json();
  const named = after.items.find(
    (entry: { source_relpath: string }) => entry.source_relpath === 'downloads/e2e-named-url.mkv',
  );
  expect(named).toBeTruthy();
  await waitForAllTerminal(page);
  const library = await (await page.request.get('/api/library?path=downloads')).json();
  expect(library.entries.map((entry: { name: string }) => entry.name)).toContain(
    'e2e-named-url.mkv',
  );
});

test('uploading a local file adds an item and stores it in uploads', async ({ page }) => {
  await openApp(page);
  await page.getByRole('button', { name: 'New job', exact: true }).click();
  const composer = page.locator('.work-composer-modal');
  await expect(composer).toBeVisible();
  await composer.getByRole('button', { name: 'Upload', exact: true }).click();
  const fileInput = composer.locator('input[type="file"]');

  await fileInput.setInputFiles({
    name: 'notes.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from('not a video'),
  });
  await expect(composer.getByText('Choose an MKV file to upload.')).toBeVisible();
  await expect(composer.getByRole('button', { name: 'Start full run' })).toBeDisabled();

  await fileInput.setInputFiles({
    name: 'uploaded-e2e.mkv',
    mimeType: 'video/x-matroska',
    buffer: Buffer.from('uploaded-e2e-bytes'),
  });
  await expect(composer.locator('.selected-file')).toContainText('uploaded-e2e.mkv');
  await composer.getByLabel(/Source filename/).fill('named-e2e.mkv');
  await composer.getByRole('button', { name: 'Start full run' }).click();
  await expect(composer).toHaveCount(0);
  await expect(page).toHaveURL(/#\/work$/);

  const state = await (await page.request.get('/api/state')).json();
  const item = state.items.find(
    (entry: { source_relpath: string }) => entry.source_relpath === 'uploads/named-e2e.mkv',
  );
  expect(item).toBeTruthy();
  const library = await (await page.request.get('/api/library?path=uploads')).json();
  expect(library.entries.map((entry: { name: string }) => entry.name)).toContain('named-e2e.mkv');
  expect(library.entries.map((entry: { name: string }) => entry.name)).not.toContain(
    'uploaded-e2e.mkv',
  );
  await waitForAllTerminal(page);
});

test('preview visual range selector updates timestamp and duration from source timeline', async ({ page }) => {
  await openApp(page);
  await openMediaTab(page, 'Review');
  await page.getByRole('button', { name: '+ Create preview session' }).click();
  const composer = page.locator('.work-composer-modal');
  await expect(composer).toBeVisible();
  await composer.locator('.library-picker').getByText('sample.mkv').click();
  const picker = composer.locator('.source-range-picker');
  await expect(picker.locator('video')).toBeVisible({ timeout: 20_000 });
  const timeline = picker.locator('.source-timeline');
  await expect(timeline).toBeVisible();

  const startInput = picker.getByLabel('Start timestamp');
  const durationInput = picker.getByLabel('Clip duration');
  await startInput.fill('0.5');
  await startInput.blur();
  await durationInput.fill('0.5');
  await durationInput.blur();
  await expect(picker.locator('.source-timeline-labels')).toContainText(
    'Selected 0:00.5 → 0:01.0 (0.5s)',
  );

  const box = await timeline.boundingBox();
  const handle = picker.locator('.timeline-handle.end');
  const handleBox = await handle.boundingBox();
  expect(box && handleBox).toBeTruthy();
  if (box && handleBox) {
    await page.mouse.move(handleBox.x + handleBox.width / 2, handleBox.y + handleBox.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * 0.75, handleBox.y + handleBox.height / 2, {
      steps: 5,
    });
    await page.mouse.up();
  }
  await expect(picker.locator('.source-timeline-labels')).toContainText(
    'Selected 0:00.5 → 0:01.5 (1.0s)',
  );
  await expect(durationInput).toHaveValue('1');

  await composer.getByRole('button', { name: 'Create preview session' }).click();
  await expect(composer).toHaveCount(0);
  await expect(page.getByText('Preview session created.')).toBeVisible();
  const state = await (await page.request.get('/api/state')).json();
  const session = state.preview_sessions.find(
    (entry: { source_relpath: string }) => entry.source_relpath === 'sample.mkv',
  );
  expect(session).toBeTruthy();
  expect(session.timestamp).toBe(0.5);
  expect(session.duration).toBe(1);
  await expect(page.locator('.preview-render-row .badge')).toHaveText('Completed', {
    timeout: 20_000,
  });
  page.once('dialog', (dialog) => dialog.accept());
  await page.getByRole('button', { name: 'Delete preview session' }).click();
  await expect(page.getByText('Preview session deleted.')).toBeVisible();
});

test('preview session can upload a source file', async ({ page }) => {
  await openApp(page);
  await openMediaTab(page, 'Review');
  await page.getByRole('button', { name: '+ Create preview session' }).click();
  const composer = page.locator('.work-composer-modal');
  await expect(composer).toBeVisible();
  await composer.getByRole('button', { name: 'Upload', exact: true }).click();
  const fileInput = composer.locator('input[type="file"]');
  const sample = fs.readFileSync(
    path.resolve(process.env.E2E_ROOT ?? '/tmp/opencode/enhancia-e2e-root', 'library/sample.mkv'),
  );
  await fileInput.setInputFiles({
    name: 'preview-upload.mkv',
    mimeType: 'video/x-matroska',
    buffer: sample,
  });
  await expect(composer.locator('.selected-file')).toContainText('preview-upload.mkv');
  await composer.getByLabel(/Source filename/).fill('preview-named.mkv');
  await composer.getByRole('button', { name: 'Upload source' }).click();
  await expect(composer.locator('.source-range-picker video')).toBeVisible({ timeout: 20_000 });
  const durationInput = composer.getByLabel('Clip duration');
  await durationInput.fill('1');
  await durationInput.blur();
  await composer.getByRole('button', { name: 'Create preview session' }).click();
  await expect(composer).toHaveCount(0);
  await expect(page.getByText('Preview session created.')).toBeVisible();
  await expect(page.locator('.preview-render-row .badge')).toHaveText('Completed', {
    timeout: 20_000,
  });
  const state = await (await page.request.get('/api/state')).json();
  const session = state.preview_sessions.find(
    (entry: { source_relpath: string }) =>
      entry.source_relpath === 'uploads/preview-named.mkv',
  );
  expect(session).toBeTruthy();
  expect(session.clip_status).toBe('ready');
  const library = await (await page.request.get('/api/library?path=uploads')).json();
  expect(library.entries.map((entry: { name: string }) => entry.name)).toContain(
    'preview-named.mkv',
  );
  expect(library.entries.map((entry: { name: string }) => entry.name)).not.toContain(
    'preview-upload.mkv',
  );
  page.once('dialog', (dialog) => dialog.accept());
  await page.getByRole('button', { name: 'Delete preview session' }).click();
  await expect(page.getByText('Preview session deleted.')).toBeVisible();
});

test('preview session can download a source URL', async ({ page }) => {
  await openApp(page);
  await openMediaTab(page, 'Review');
  await page.getByRole('button', { name: '+ Create preview session' }).click();
  const composer = page.locator('.work-composer-modal');
  await expect(composer).toBeVisible();
  await composer.getByRole('button', { name: 'URL', exact: true }).click();
  await composer
    .getByPlaceholder('https://example.com/video or a yt-dlp supported page')
    .fill('https://example.com/e2e-preview.mkv');
  await composer.getByLabel(/Source filename/).fill('preview-url-named.mkv');
  const durationInput = composer.getByLabel('Clip duration');
  await durationInput.fill('1');
  await durationInput.blur();
  await composer.getByRole('button', { name: 'Create preview session' }).click();
  await expect(composer).toHaveCount(0);
  await expect(page.getByText('Preview session created.')).toBeVisible();
  await expect(page.locator('.preview-render-row .badge')).toHaveText('Completed', {
    timeout: 20_000,
  });
  const state = await (await page.request.get('/api/state')).json();
  const session = state.preview_sessions.find(
    (entry: { source_url: string | null }) =>
      entry.source_url === 'https://example.com/e2e-preview.mkv',
  );
  expect(session).toBeTruthy();
  expect(session.source_relpath).toBe('downloads/preview-url-named.mkv');
  expect(session.clip_status).toBe('ready');
  expect(session.download_progress).toBe(100);
  const library = await (await page.request.get('/api/library?path=downloads')).json();
  expect(library.entries.map((entry: { name: string }) => entry.name)).toContain(
    'preview-url-named.mkv',
  );
  page.once('dialog', (dialog) => dialog.accept());
  await page.getByRole('button', { name: 'Delete preview session' }).click();
  await expect(page.getByText('Preview session deleted.')).toBeVisible();
});

test('library picker renames and deletes a file and updates the selected source', async ({ page }) => {
  const sample = fs.readFileSync(
    path.resolve(process.env.E2E_ROOT ?? '/tmp/opencode/enhancia-e2e-root', 'library/sample.mkv'),
  );
  const created = await page.request.post('/api/library/uploads?filename=e2e-manage.mkv', {
    headers: { 'Content-Type': 'application/octet-stream' },
    data: sample,
  });
  expect(created.status()).toBe(201);

  await openApp(page);
  await openMediaTab(page, 'Library');
  const picker = page.locator('.library-picker');
  await picker.locator('.library-entry.directory').filter({ hasText: 'uploads' }).click();
  await expect(picker.getByText('e2e-manage.mkv', { exact: false })).toBeVisible();
  await picker.getByText('e2e-manage.mkv', { exact: false }).click();
  await expect(picker.locator('.library-entry.file.selected')).toContainText('e2e-manage.mkv');
  await expect(page.locator('.library-detail-panel')).toContainText('uploads/e2e-manage.mkv');

  await picker.getByRole('button', { name: 'Rename e2e-manage.mkv' }).click();
  await picker.getByLabel('New filename for e2e-manage.mkv').fill('e2e-renamed.mkv');
  await picker.getByRole('button', { name: 'Save' }).click();
  await expect(
    picker.locator('.library-entry.file', { hasText: 'e2e-renamed.mkv' }),
  ).toBeVisible();
  await expect(
    picker.locator('.library-entry.file', { hasText: 'e2e-manage.mkv' }),
  ).toHaveCount(0);
  await expect(page.locator('.library-detail-panel')).toContainText('uploads/e2e-renamed.mkv');

  page.once('dialog', (dialog) => dialog.accept());
  await picker.getByRole('button', { name: 'Delete e2e-renamed.mkv' }).click();
  await expect(
    picker.locator('.library-entry.file', { hasText: 'e2e-renamed.mkv' }),
  ).toHaveCount(0);
  await expect(page.locator('.library-detail-panel')).toHaveCount(0);
  const library = await (await page.request.get('/api/library?path=uploads')).json();
  expect(library.entries.map((entry: { name: string }) => entry.name)).not.toContain(
    'e2e-renamed.mkv',
  );
});

test('mobile layout stays within the viewport with full-screen composer and popovers', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const noOverflow = () =>
    page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

  await openApp(page);
  expect(await noOverflow()).toBe(true);

  await page.locator('.topbar-status .status-chip').first().click();
  const popover = page.locator('.status-popover');
  await expect(popover).toBeVisible();
  const popoverBox = await popover.boundingBox();
  expect(popoverBox).not.toBeNull();
  if (popoverBox) {
    expect(popoverBox.x).toBeGreaterThanOrEqual(0);
    expect(popoverBox.x + popoverBox.width).toBeLessThanOrEqual(391);
    expect(popoverBox.y).toBeGreaterThanOrEqual(0);
  }
  await page.keyboard.press('Escape');
  await expect(popover).toHaveCount(0);

  await page.locator('.new-trigger').click();
  const modal = page.locator('.work-composer-modal');
  await expect(modal).toBeVisible();
  const modalBox = await modal.boundingBox();
  expect(modalBox).not.toBeNull();
  if (modalBox) {
    expect(modalBox.width).toBeGreaterThanOrEqual(389);
    expect(modalBox.height).toBeGreaterThanOrEqual(840);
  }
  expect(await noOverflow()).toBe(true);
  await modal.getByRole('button', { name: 'Jellyfin', exact: true }).click();
  await expect(modal.locator('.jellyfin-picker')).toBeVisible();
  await modal.locator('.jellyfin-entry', { hasText: 'Movie (2021)' }).click();
  expect(await noOverflow()).toBe(true);
  await page.getByRole('button', { name: 'Close new job' }).click();
  await expect(modal).toHaveCount(0);

  await openSetupTab(page, 'Schedule & Workers');
  await expect(page.locator('.settings-form')).toBeVisible();
  await expect(page.locator('.settings-form')).toContainText('Jellyfin URL');
  expect(await noOverflow()).toBe(true);

  await openMediaTab(page, 'Library');
  await page
    .locator('.library-source-switch')
    .getByRole('button', { name: 'Jellyfin', exact: true })
    .click();
  const mobileLibraryPicker = page.locator('.library-browser-panel .jellyfin-picker');
  await expect(mobileLibraryPicker).toBeVisible();
  const mobileJellyfinEntry = mobileLibraryPicker.locator('.jellyfin-entry', {
    hasText: 'Movie (2021)',
  });
  await expect(mobileJellyfinEntry).toBeVisible();
  await mobileJellyfinEntry.click();
  await expect(page.locator('.library-detail-panel')).toContainText('Movie (2021).mkv');
  expect(await noOverflow()).toBe(true);

  await openMediaTab(page, 'Review');
  await expect(page.getByRole('heading', { name: 'Media', exact: true })).toBeVisible();
  expect(await noOverflow()).toBe(true);
});

test('mobile Review shows the player before candidates with full-screen comparison', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const state = await (await page.request.get('/api/state')).json();
  const pipeline = state.pipelines.find((entry: { technical_name: string }) => entry.technical_name === 'Upscale');
  expect(pipeline).toBeTruthy();
  const created = await page.request.post('/api/previews/sessions', {
    data: {
      source_relpath: 'sample.mkv',
      timestamp: 0,
      duration: 1,
      candidates: [{ label: 'Mobile config', pipeline_id: pipeline.id }],
    },
  });
  expect(created.status()).toBe(201);
  const session = await created.json();

  await page.goto(`/#/media/review?session=${session.id}`);
  await expect(page.getByRole('heading', { name: 'Media', exact: true })).toBeVisible();
  await expect(page.locator('.preview-render-row .badge')).toHaveText('Completed', {
    timeout: 20_000,
  });
  await expect(page.locator('.review-viewer video')).toBeVisible({ timeout: 20_000 });
  const noOverflow = () =>
    page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
  await expect.poll(noOverflow).toBe(true);

  const stageBox = await page.locator('.review-stage').boundingBox();
  const navigatorBox = await page.locator('.review-navigator').boundingBox();
  expect(stageBox && navigatorBox).toBeTruthy();
  expect(stageBox?.y ?? 0).toBeLessThan(navigatorBox?.y ?? 0);

  const compareButton = page
    .locator('.review-stage-head')
    .getByRole('button', { name: 'Compare', exact: true });
  await expect(compareButton).toBeEnabled();
  await compareButton.click();
  const modal = page.locator('.compare-modal');
  await expect(modal).toBeVisible();
  const modalBox = await modal.boundingBox();
  expect(modalBox).not.toBeNull();
  expect(modalBox?.width ?? 0).toBeGreaterThanOrEqual(389);
  expect(modalBox?.height ?? 0).toBeGreaterThanOrEqual(840);
  await expect.poll(noOverflow).toBe(true);
  await page.getByRole('button', { name: 'Close compare viewer' }).click();
  await expect(modal).toHaveCount(0);

  page.once('dialog', (dialog) => dialog.accept());
  await page.getByRole('button', { name: 'Delete preview session' }).click();
  await expect(page.getByText('Preview session deleted.')).toBeVisible();
});


test('Jellyfin settings, browsing, full-run delivery and inspector status', async ({ page }) => {
  await openApp(page);
  await openSetupTab(page, 'Schedule & Workers');
  const settingsForm = page.locator('.settings-form');
  await expect(settingsForm).toContainText('Jellyfin');
  await expect(settingsForm.getByLabel('Jellyfin URL')).toHaveValue(/^http:\/\/127\.0\.0\.1:/);
  await expect(settingsForm.locator('input[type="password"]')).toHaveValue('');
  await settingsForm.getByRole('button', { name: 'Test connection' }).click();
  await expect(settingsForm).toContainText('Connected to Fake Jellyfin 12.4.0');
  await expect(settingsForm).toContainText('plugin 1.2.0.0');

  // Editing the URL keeps the explicit remove-key choice; Reset restores both fields.
  const removeKey = settingsForm.getByLabel('Remove saved API key on save');
  await removeKey.check();
  await expect(settingsForm.getByRole('button', { name: 'Test connection' })).toBeDisabled();
  await settingsForm.getByLabel('Jellyfin URL').fill('http://127.0.0.1:1');
  await expect(removeKey).toBeChecked();
  await settingsForm.getByRole('button', { name: 'Reset' }).click();
  await expect(removeKey).not.toBeChecked();
  await expect(settingsForm.getByLabel('Jellyfin URL')).toHaveValue(/^http:\/\/127\.0\.0\.1:/);
  await expect(settingsForm.getByRole('button', { name: 'Test connection' })).toBeEnabled();

  // The unified composer can browse Jellyfin libraries for both modes.
  await page.getByRole('button', { name: 'New job', exact: true }).click();
  const composer = page.locator('.work-composer-modal');
  await expect(composer).toBeVisible();
  await composer.getByRole('button', { name: 'Jellyfin', exact: true }).click();
  const jellyfinPicker = composer.locator('.jellyfin-picker');
  await expect(jellyfinPicker).toBeVisible();
  const entry = jellyfinPicker.locator('.jellyfin-entry', { hasText: 'Movie (2021)' });
  await expect(entry).toBeVisible();
  await entry.click();
  await expect(composer.locator('.selected-source')).toContainText('Movie (2021)');
  await expect(composer.locator('.selected-source')).toContainText('Movie (2021).mkv');
  await composer.locator('.work-mode').getByRole('button', { name: 'Preview' }).click();
  await expect(composer.getByText('The Jellyfin item downloads first')).toBeVisible();
  await composer.locator('.work-mode').getByRole('button', { name: 'Full run' }).click();
  await expect(composer.locator('.output-preview')).toContainText('outputs/upscale/Movie (2021) - Enhanced (Upscale).mkv');
  const renameOriginal = composer.getByLabel(/Keep the Jellyfin original as/);
  await expect(renameOriginal).not.toBeChecked();
  await expect(composer).toContainText('Movie (2021) - Original.mkv');
  await composer.getByRole('button', { name: 'Start full run' }).click();
  await expect(composer).toHaveCount(0);
  await expect(page).toHaveURL(/#\/work$/);

  const history = page.locator('.history-card', { hasText: 'Movie (2021)' }).first();
  await expect(history).toBeVisible({ timeout: 20_000 });
  await expect(history).toContainText('Jellyfin delivered', { timeout: 20_000 });
  const delivered = path.resolve(
    process.env.E2E_ROOT ?? '/tmp/opencode/enhancia-e2e-root',
    'jellyfin-media/Movies/Movie (2021)/Movie (2021) - Enhanced (Upscale).mkv',
  );
  await expect.poll(() => fs.existsSync(delivered), { timeout: 20_000 }).toBe(true);

  await history.locator('.history-open').click();
  const drawer = page.locator('.inspector-drawer');
  await expect(drawer).toBeVisible();
  await expect(drawer).toContainText('Jellyfin delivery');
  await expect(drawer).toContainText('Jellyfin delivered');
  await expect(drawer).toContainText('Movie (2021) - Enhanced (Upscale).mkv');
  await page.keyboard.press('Escape');
  await expect(drawer).toHaveCount(0);

  // Media Library can browse Jellyfin and restore the selected item after reload.
  await openMediaTab(page, 'Library');
  await page
    .locator('.library-source-switch')
    .getByRole('button', { name: 'Jellyfin', exact: true })
    .click();
  const libraryPicker = page.locator('.library-browser-panel .jellyfin-picker');
  await expect(libraryPicker).toBeVisible();
  await libraryPicker.locator('.jellyfin-entry', { hasText: 'Movie (2021)' }).click();
  await expect(page.locator('.library-detail-panel')).toContainText('Movie (2021).mkv');
  await expect(page).toHaveURL(/source=jellyfin/);
  await expect(page).toHaveURL(/jfItem=/);
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Media', exact: true })).toBeVisible();
  await expect(page.locator('.library-detail-panel')).toContainText('Movie (2021).mkv');

  await page.locator('.library-detail-panel').getByRole('button', { name: 'Start full run' }).click();
  const prefilled = page.locator('.work-composer-modal');
  await expect(prefilled).toBeVisible();
  await expect(
    prefilled.locator('.modal-section .section-head .segmented button.active'),
  ).toHaveText('Jellyfin');
  await expect(prefilled.locator('.selected-source')).toContainText('Movie (2021).mkv');
  await prefilled.getByRole('button', { name: 'Close new job' }).click();
  await expect(prefilled).toHaveCount(0);
});


test('Jellyfin large library browsing filters, sorts, virtualizes and auto-loads pages', async ({
  page,
}) => {
  await openApp(page);
  await page.locator('.topbar').getByRole('button', { name: 'New job', exact: true }).click();
  const composer = page.locator('.work-composer-modal');
  await composer.getByRole('button', { name: 'Jellyfin', exact: true }).click();
  const picker = composer.locator('.jellyfin-picker');
  const summary = picker.locator('.jellyfin-summary');
  await expect(picker.getByLabel('Jellyfin library')).toBeVisible();
  await picker.getByLabel('Jellyfin library').selectOption({ label: 'Zzz Large Library' });
  await expect(summary).toHaveText('Loaded 50 of 600 items');

  const entries = picker.locator('.jellyfin-entry');
  await expect(entries.first()).toContainText('Mixed 000');
  const rendered = await entries.count();
  expect(rendered).toBeGreaterThan(0);
  expect(rendered).toBeLessThan(50);

  const list = picker.locator('.jellyfin-list');
  await list.evaluate((element) => {
    element.scrollTop = element.scrollHeight;
  });
  await expect(summary).toHaveText('Loaded 100 of 600 items');
  expect(await entries.count()).toBeLessThan(50);

  await picker.getByLabel('Item type').selectOption('movies');
  await expect(summary).toHaveText('Loaded 50 of 400 items');
  await picker.getByLabel('Item type').selectOption('episodes');
  await expect(summary).toHaveText('Loaded 50 of 100 items');
  await picker.getByLabel('Item type').selectOption('other');
  await expect(summary).toHaveText('Loaded 50 of 100 items');
  await picker.getByLabel('Item type').selectOption('all');
  await expect(summary).toHaveText('Loaded 50 of 600 items');

  await picker.getByLabel('Sort by').selectOption('year');
  await expect(summary).toHaveText('Loaded 50 of 600 items');
  await expect(entries.first()).toContainText('Mixed 599');
  await expect.poll(() => list.evaluate((element) => element.scrollTop)).toBe(0);
  await entries.first().click();
  await expect(composer.locator('.selected-source')).toContainText('Mixed 599.mkv');
});

test('Jellyfin browsing aborts stale searches and keeps previous results visible', async ({
  page,
}) => {
  await openApp(page);
  await page.locator('.topbar').getByRole('button', { name: 'New job', exact: true }).click();
  const composer = page.locator('.work-composer-modal');
  await composer.getByRole('button', { name: 'Jellyfin', exact: true }).click();
  const picker = composer.locator('.jellyfin-picker');
  const oldEntry = picker.locator('.jellyfin-entry', { hasText: 'Movie (2021)' });
  await expect(oldEntry).toBeVisible();

  const failed: string[] = [];
  page.on('requestfailed', (request) => {
    if (request.url().includes('/api/jellyfin/items?')) failed.push(request.url());
  });
  let slowStarted!: () => void;
  const slowRequested = new Promise<void>((resolve) => (slowStarted = resolve));
  let releaseSlow!: () => void;
  const slowReleased = new Promise<void>((resolve) => (releaseSlow = resolve));
  const itemsRoute = /\/api\/jellyfin\/items(\?|$)/;
  const handler = async (route: import('@playwright/test').Route) => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/jellyfin/items' && url.searchParams.get('search') === 'SlowQuery') {
      slowStarted();
      await slowReleased;
      await route.continue().catch(() => {});
      return;
    }
    await route.continue().catch(() => {});
  };
  await page.route(itemsRoute, handler);
  try {
    const searchInput = picker.getByLabel('Search items');
    await searchInput.fill('SlowQuery');
    await slowRequested;
    await expect(oldEntry).toBeVisible();
    await expect(picker.locator('.jellyfin-foot')).toContainText('Updating results…');

    const movieResponse = page.waitForResponse((response) => {
      const url = new URL(response.url());
      return (
        url.pathname === '/api/jellyfin/items' &&
        url.searchParams.get('search') === 'Movie' &&
        response.ok()
      );
    });
    await searchInput.fill('Movie');
    await expect.poll(() => failed.some((url) => url.includes('search=SlowQuery'))).toBe(true);
    releaseSlow();
    await movieResponse;
    await expect(picker.locator('.jellyfin-foot')).not.toContainText('Updating results…');
    await expect(picker.locator('.jellyfin-summary')).toHaveText('1 item');
    await expect(oldEntry).toBeVisible();
    await expect(picker.locator('.error')).toHaveCount(0);
  } finally {
    releaseSlow();
    await page.unroute(itemsRoute, handler);
  }
});

test('Jellyfin preview downloads source, renders and never delivers', async ({ page }) => {
  await openApp(page);
  const state = await (await page.request.get('/api/state')).json();
  const pipeline = state.pipelines.find((entry: { technical_name: string }) => entry.technical_name === 'Upscale');
  expect(pipeline).toBeTruthy();
  const created = await page.request.post('/api/previews/sessions', {
    data: {
      source_jellyfin_id: 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
      timestamp: 0,
      duration: 1,
      candidates: [{ label: 'Jellyfin preview', pipeline_id: pipeline.id }],
    },
  });
  expect(created.status()).toBe(201);
  const session = await created.json();
  await page.goto(`/#/media/review?session=${session.id}`);
  await expect(page.locator('.preview-render-row .badge')).toHaveText('Completed', {
    timeout: 20_000,
  });
  await expect(page.locator('.review-viewer video')).toBeVisible({ timeout: 20_000 });

  const latest = await (await page.request.get('/api/state')).json();
  const item = latest.items.find((entry: { session_id: string | null }) => entry.session_id === session.id);
  expect(item).toBeTruthy();
  expect(item.kind).toBe('preview');
  expect(item.jellyfin_delivery_state).toBe('none');
  expect(fs.existsSync(path.resolve(
    process.env.E2E_ROOT ?? '/tmp/opencode/enhancia-e2e-root',
    'jellyfin-media/Movies/Movie (2021)/Movie (2021) - Enhanced (Upscale) 2.mkv',
  ))).toBe(false);

  const removed = await page.request.delete(`/api/previews/sessions/${session.id}`);
  expect(removed.status()).toBe(204);
});
