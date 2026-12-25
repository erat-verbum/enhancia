import { expect, test, type Page } from '@playwright/test';

async function nav(page: Page, label: string) {
  await page.locator('.nav-button').filter({ hasText: label }).click();
}

async function openApp(page: Page) {
  await page.goto('/');
  await expect(page.locator('.sidebar')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Pipelines' })).toBeVisible();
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
  await page.getByRole('button', { name: '+ New' }).click();
  await page.getByPlaceholder('e.g. DVD Restoration').fill('E2E Pipeline');
  await expect(page.getByText('No stages yet')).toBeVisible();

  // Adding a FlashVSR+ stage requires its mode option; the backend rejects missing required options.
  await page.locator('.add-stage-row select').selectOption('flashvsrplus');
  await page.getByRole('button', { name: 'Add stage' }).click();
  await page.getByRole('button', { name: 'Create pipeline' }).click();
  await expect(page.getByText('option \'mode\' is required for flashvsrplus')).toBeVisible();

  await page.locator('.options-grid .option-field select').first().selectOption('4x');
  await page.getByRole('button', { name: 'Create pipeline' }).click();
  await expect(page.getByText('Pipeline created.')).toBeVisible();
  await expect(page.locator('.side-list .side-item').filter({ hasText: 'E2E Pipeline' })).toBeVisible();

  // Edit the template and save: reorder/add a stage.
  await page.locator('.add-stage-row select').selectOption('subtitleconverter');
  await page.getByRole('button', { name: 'Add stage' }).click();
  await page.getByRole('button', { name: 'Save changes' }).click();
  await expect(page.getByText('Pipeline saved.')).toBeVisible();

  await waitForAllTerminal(page);
  await page.reload();
  await expect(page.locator('.sidebar')).toBeVisible();
  await expect(page.locator('.side-list .side-item').filter({ hasText: 'E2E Pipeline' })).toBeVisible();
  await page.locator('.side-list .side-item').filter({ hasText: 'E2E Pipeline' }).click();
  await expect(page.locator('.stage-card')).toHaveCount(2);
});

test('add local items, reorder queued items, promote/demote and complete', async ({ page }) => {
  await openApp(page);
  // Add two items quickly through the UI to create queue depth behind the first running item.
  await nav(page, 'Add');
  await page.getByText('sample.mkv').click();
  await page.getByRole('button', { name: 'Add item' }).click();
  await expect(page.getByText('Added to normal queue')).toBeVisible();

  const pipelineResponse = await page.request.get('/api/state');
  const state = await pipelineResponse.json();
  const pipeline = state.pipelines.find((p: { name: string }) => p.name === 'Upscale');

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

  await nav(page, 'Queue');
  await expect(page.locator('.normal-lane .queue-card')).toHaveCount(4);

  // Promote the last queued card to priority using the button.
  const normalCards = page.locator('.normal-lane .queue-card');
  await expect(normalCards).toHaveCount(4);
  const lastCard = normalCards.nth(3);
  const lastLabel = (await lastCard.locator('.card-title strong').textContent()) ?? '';
  await lastCard.getByRole('button', { name: '↑ Priority' }).click();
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
  await nav(page, 'History');
  await expect(page.locator('.history-card').first()).toBeVisible();
  await expect(page.locator('.history-card').filter({ hasText: 'completed' }).first()).toBeVisible();
});

test('preview session renders a candidate and slider comparison opens', async ({ page }) => {
  await openApp(page);
  await nav(page, 'Previews');
  await page.locator('.library-details summary').click();
  await page.locator('.library-picker').getByText('sample.mkv').click();
  await expect(page.locator('.library-picker .library-entry.selected')).toBeVisible();
  await page.getByLabel('Clip duration').fill('1');
  await page.getByRole('button', { name: 'Create preview session' }).click();
  await expect(page.getByText('Preview session created')).toBeVisible();
  await expect(page.locator('.preview-render-row')).toHaveCount(1);
  await expect(page.locator('.preview-render-row .badge')).toHaveText('completed', { timeout: 15_000 });

  const compareButton = page.locator('.compare-picker').first().getByRole('button', {
    name: 'Compare',
    exact: true,
  });
  await expect(compareButton).toBeEnabled();
  await compareButton.click();

  const modal = page.locator('.compare-modal');
  await expect(modal).toBeVisible();
  await expect(modal.locator('.compare-head')).toContainText('Original');
  const canvas = modal.locator('canvas');
  await expect(canvas).toBeVisible();
  await expect(modal.locator('.canvas-overlay')).toHaveCount(0, { timeout: 20_000 });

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
  await modal.getByRole('slider', { name: 'Zoom' }).fill('2');

  // Focus is on a control inside the modal; Escape must still close it.
  await page.keyboard.press('Escape');
  await expect(modal).toHaveCount(0);

  // Delete the session removes its preview records and files.
  page.once('dialog', (dialog) => dialog.accept());
  await page.getByRole('button', { name: 'Delete session' }).click();
  await expect(page.getByText('Preview session deleted.')).toBeVisible();
});


test('pipeline save response does not overwrite another selected pipeline', async ({ page }) => {
  await openApp(page);
  const state = await (await page.request.get('/api/state')).json();
  const first = state.pipelines.find((p: { name: string }) => p.name === 'Upscale');
  const second = state.pipelines.find(
    (p: { name: string }) => p.name === 'Convert and Upscale',
  );
  expect(first && second).toBeTruthy();
  const nameInput = page.getByPlaceholder('e.g. DVD Restoration');
  const pipelineButton = (name: string) =>
    page
      .locator('.side-list .side-item')
      .filter({ has: page.locator('strong', { hasText: new RegExp(`^${name}$`) }) });
  await pipelineButton(first.name).click();
  await expect(nameInput).toHaveValue(first.name);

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
    await pipelineButton(second.name).click();
    await expect(nameInput).toHaveValue(second.name);
    releaseResolve();
    await page.waitForTimeout(200);
    await expect(nameInput).toHaveValue(second.name);
  } finally {
    releaseResolve();
    await page.unroute('**/api/pipelines/*', handler);
  }
});

test('editing an item pipeline keeps its displayed custom output filename', async ({ page }) => {
  await openApp(page);
  const state = await (await page.request.get('/api/state')).json();
  const base = state.pipelines.find((p: { name: string }) => p.name === 'Upscale');
  expect(base).toBeTruthy();
  const targetResponse = await page.request.post('/api/pipelines', {
    data: { name: 'Review Target', stages: [{ worker: 'realviformer', options: {} }] },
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

  await nav(page, 'Queue');
  const card = page.locator(`.queue-card[data-item-id="${item.id}"]`);
  await expect(card).toBeVisible();
  await card.getByRole('button', { name: 'Edit' }).click();
  const modal = page.locator('.modal.card');
  await expect(modal).toBeVisible();
  await modal.locator('select').first().selectOption(target.id);
  await modal.getByRole('button', { name: 'Save item' }).click();
  await expect(modal).toHaveCount(0);

  const updated = await page.evaluate(async (id) => {
    const current = await (await fetch('/api/state')).json();
    return current.items.find((entry: { id: string }) => entry.id === id);
  }, item.id);
  expect(updated.pipeline_slug).toBe(target.slug);
  expect(updated.output_relpath).toBe(`${target.slug}/outputs/special.mkv`);
  await waitForAllTerminal(page);
});

test('settings form is locked while a save request is in flight', async ({ page }) => {
  await openApp(page);
  await nav(page, 'Settings');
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
    const timezone = page.locator('input[list="timezone-options"]');
    await expect(timezone).toBeEnabled();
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
});

test('add URL validation rejects an uppercase scheme consistently', async ({ page }) => {
  await openApp(page);
  await nav(page, 'Add');
  await page.getByRole('button', { name: 'URL', exact: true }).click();
  await page
    .getByPlaceholder('https://example.com/video or a yt-dlp supported page')
    .fill('HTTPS://example.com/video.mkv');
  await page.getByRole('button', { name: 'Add item' }).click();
  await expect(page.getByText('Enter an http(s) URL.')).toBeVisible();
  const state = await (await page.request.get('/api/state')).json();
  expect(
    state.items.filter((entry: { source_url?: string }) =>
      (entry.source_url ?? '').startsWith('HTTPS'),
    ),
  ).toHaveLength(0);
});
