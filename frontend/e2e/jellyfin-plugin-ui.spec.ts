import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';

const pluginScript = fs.readFileSync(
  path.resolve(import.meta.dirname, '../../jellyfin-plugin/Enhancia.Plugin/Web/enhancia.js'),
  'utf8',
);

type PluginStage = {
  index: number;
  worker: string;
  label: string;
  status: string;
  percent: number;
  eta_seconds: number | null;
  error: string | null;
};

type PluginJob = {
  id: string;
  label: string;
  status: string;
  queue: 'normal' | 'priority';
  percent: number;
  stage_index: number;
  stage_count: number;
  stage_status: string;
  stages: PluginStage[];
  eta_seconds: number | null;
  eta_at: string | null;
  wait_reason: string | null;
  error: string | null;
  pipeline_name: string;
  jellyfin_item_id: string;
  jellyfin_delivery_state: string;
  jellyfin_delivery_progress: number;
  jellyfin_delivery_error: string | null;
  can_pause: boolean;
  can_resume: boolean;
  can_cancel: boolean;
};

type PluginSource = {
  id: string;
  name: string;
  filename: string;
  mkv: boolean;
  default: boolean;
  size: number | null;
};

type PluginContext = {
  item: {
    id: string;
    type: string;
    label: string;
    mkv: boolean;
    queueable: boolean;
    reason: string | null;
    target_count: number;
    skipped_count: number;
    available_count: number;
    sources?: PluginSource[];
  };
  pipelines: Array<{
    id: string;
    technical_name: string;
    display_name: string | null;
    slug: string;
    stages?: string[];
  }>;
  active_jobs: PluginJob[];
  last_job: PluginJob | null;
};

type PluginState = {
  context: PluginContext;
  contextForItem?: (itemId: string) => PluginContext;
  posts: Array<{ pipeline_id: string; queue: string }>;
  cancels: string[];
  pauses?: string[];
  resumes?: string[];
  postResponse?: Record<string, unknown>;
  status?: number;
  errorDetail?: string;
  postStatus?: number;
  postErrorDetail?: string;
  actionStatus?: number;
  actionErrorDetail?: string;
  holdPosts?: boolean;
  pendingPosts?: Array<() => void>;
  holdActions?: boolean;
  pendingActions?: Array<() => void>;
  onPost?: (body: Record<string, unknown>) => void;
  onCancel?: (jobId: string) => void;
  onPause?: (jobId: string) => void;
  onResume?: (jobId: string) => void;
};

function activeJob(
  id: string,
  itemId: string,
  overrides: Partial<PluginJob> = {},
): PluginJob {
  const job: PluginJob = {
    id,
    label: 'Test Movie.mkv',
    status: 'running',
    queue: 'priority',
    percent: 42,
    stage_index: 1,
    stage_count: 2,
    stage_status: 'running',
    stages: [],
    eta_seconds: 120,
    eta_at: '2026-01-05T12:02:00.000Z',
    wait_reason: null,
    error: null,
    pipeline_name: 'Upscale Display',
    jellyfin_item_id: itemId,
    jellyfin_delivery_state: 'scheduled',
    jellyfin_delivery_progress: 0,
    jellyfin_delivery_error: null,
    can_pause: false,
    can_resume: false,
    can_cancel: true,
    ...overrides,
  };
  if (!overrides.stages) {
    const current = Math.max(
      0,
      Math.min(job.stage_count - 1, job.stage_index - 1),
    );
    job.stages = Array.from({ length: job.stage_count }, (_, index) => {
      let status = 'pending';
      let percent = 0;
      let etaSeconds: number | null = null;
      let error: string | null = null;
      if (job.status === 'completed') {
        status = 'completed';
        percent = 100;
      } else if (job.status === 'cancelled') {
        if (index < current) {
          status = 'completed';
          percent = 100;
        } else if (index === current) {
          status = 'cancelled';
          percent = job.percent;
        }
      } else if (job.status === 'failed') {
        if (index < current) {
          status = 'completed';
          percent = 100;
        } else if (index === current) {
          status = 'failed';
          percent = job.percent;
          error = job.error;
        }
      } else if (index < current) {
        status = 'completed';
        percent = 100;
      } else if (index === current) {
        if (job.status === 'queued') {
          status = 'pending';
        } else {
          status = 'running';
          percent = job.percent;
          etaSeconds = 120;
        }
      }
      return {
        index,
        worker: index === 0 ? 'realviformer' : 'subtitleconverter',
        label: index === 0 ? 'RealViformer' : 'Subtitle converter',
        status,
        percent,
        eta_seconds: etaSeconds,
        error,
      };
    });
  }
  if (!('eta_seconds' in overrides)) {
    job.eta_seconds = job.status === 'running' ? 120 : null;
  }
  if (!('eta_at' in overrides)) {
    job.eta_at = job.eta_seconds !== null ? '2026-01-05T12:02:00.000Z' : null;
  }
  if (!('can_pause' in overrides)) {
    job.can_pause = ['running', 'waiting_schedule', 'preempted'].includes(job.status);
  }
  if (!('can_resume' in overrides)) {
    job.can_resume = job.status === 'paused';
  }
  return job;
}

async function openPluginFixture(
  page: Page,
  state: PluginState,
  itemId: string,
  options: { dark?: boolean } = {},
) {
  const dark = options.dark !== false;
  await page.addInitScript(() => {
    (window as unknown as { ApiClient: unknown }).ApiClient = {
      accessToken: () => 'test-token',
    };
  });
  await page.route('**/plugin-ui-fixture*', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'text/html; charset=utf-8',
      body: `<!doctype html>
<html>
  <head><title>Plugin fixture</title></head>
  <body style="${dark ? 'background:#101318;color:#e8edf4;' : 'background:#ffffff;color:#1f2733;'}">
    <div id="itemDetailPage">
      <div class="detailPagePrimaryContent">
        <div class="detailRibbon">
          <div class="mainDetailButtons">
            <button type="button" class="button-flat detailButton btnUserRating">Heart</button>
            <button type="button" class="button-flat detailButton btnMoreCommands">More</button>
          </div>
        </div>
        <div class="detailSection"><p class="overview">Overview</p></div>
      </div>
    </div>
    <script src="/Enhancia/Web/enhancia.js"></script>
  </body>
</html>`,
    }),
  );
  await page.route('**/Enhancia/Web/enhancia.js*', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/javascript; charset=utf-8',
      body: pluginScript,
    }),
  );
  await page.route('**/Enhancia/Queue/**', async (route) => {
    const request = route.request();
    const pathname = new URL(request.url()).pathname;
    if (request.method() === 'POST') {
      const actionMatch = pathname.match(/\/Queue\/Jobs\/([^/]+)\/(cancel|pause|resume)$/);
      if (actionMatch) {
        const jobId = decodeURIComponent(actionMatch[1]);
        const action = actionMatch[2];
        if (state.actionStatus && state.actionStatus >= 400) {
          await route.fulfill({
            status: state.actionStatus,
            contentType: 'application/json',
            body: JSON.stringify({ detail: state.actionErrorDetail || 'action failed' }),
          });
          return;
        }
        if (action === 'cancel') {
          state.cancels.push(jobId);
          state.onCancel?.(jobId);
        } else if (action === 'pause') {
          state.pauses ??= [];
          state.pauses.push(jobId);
          state.onPause?.(jobId);
        } else {
          state.resumes ??= [];
          state.resumes.push(jobId);
          state.onResume?.(jobId);
        }
        if (state.holdActions) {
          await new Promise<void>((resolve) => {
            (state.pendingActions ??= []).push(resolve);
          });
        }
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            id: jobId,
            status: action === 'pause' ? 'paused' : action === 'resume' ? 'running' : 'cancelled',
          }),
        });
        return;
      }
      const body = JSON.parse(request.postData() || '{}') as Record<string, unknown>;
      state.posts.push(body as { pipeline_id: string; queue: string });
      state.onPost?.(body);
      if (state.postStatus && state.postStatus >= 400) {
        await route.fulfill({
          status: state.postStatus,
          contentType: 'application/json',
          body: JSON.stringify({ detail: state.postErrorDetail || 'request failed' }),
        });
        return;
      }
      if (state.holdPosts) {
        await new Promise<void>((resolve) => {
          (state.pendingPosts ??= []).push(resolve);
        });
      }
      await route.fulfill({
        status: 201,
        contentType: 'application/json',
        body: JSON.stringify(
          state.postResponse ?? { added: 1, item_ids: ['item_1'], skipped_active: 0 },
        ),
      });
      return;
    }
    if (state.status && state.status >= 400) {
      await route.fulfill({
        status: state.status,
        contentType: 'application/json',
        body: JSON.stringify({ detail: state.errorDetail || 'request failed' }),
      });
      return;
    }
    const itemId = decodeURIComponent(pathname.split('/').filter(Boolean).pop() || '');
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(
        state.contextForItem ? state.contextForItem(itemId) : state.context,
      ),
    });
  });
  await page.goto(`/plugin-ui-fixture#/details?id=${itemId}`);
}

async function openEnhanciaPanel(page: Page) {
  const icon = page.locator('.enhancia-detail-button');
  await expect(icon).toBeVisible();
  await icon.click();
  const panel = page.locator('.enhancia-panel');
  await expect(panel).toBeVisible();
  return { icon, panel };
}

test('Jellyfin plugin panel queues a movie and displays live processing status', async ({
  page,
}) => {
  const state: PluginState = {
    posts: [],
    cancels: [],
    context: {
      item: {
        id: 'movie-1',
        type: 'Movie',
        label: 'Test Movie (2026)',
        mkv: true,
        queueable: true,
        reason: null,
        target_count: 1,
        skipped_count: 0,
        available_count: 1,
      },
      pipelines: [
        {
          id: 'pipe_1',
          technical_name: 'upscale',
          display_name: 'Upscale Display',
          slug: 'upscale',
          stages: ['RealViformer', 'Subtitle converter'],
        },
      ],
      active_jobs: [],
      last_job: null,
    },
  };
  await openPluginFixture(page, state, 'movie-1');

  const icon = page.locator('.enhancia-detail-button');
  await expect(icon).toBeVisible();
  await expect(page.locator('.mainDetailButtons > button')).toHaveCount(3);
  const actionClasses = await page
    .locator('.mainDetailButtons > button')
    .evaluateAll((buttons) => buttons.map((button) => Array.from(button.classList)));
  expect(actionClasses[0]).toContain('btnUserRating');
  expect(actionClasses[1]).toContain('enhancia-detail-button');
  expect(actionClasses[2]).toContain('btnMoreCommands');
  await expect(page.locator('.enhancia-panel')).toHaveCount(0);

  const { panel } = await openEnhanciaPanel(page);
  await expect(panel).toHaveAttribute('id', 'enhancia-panel');
  await expect(icon).toHaveAttribute('aria-controls', 'enhancia-panel');
  await expect(panel).toHaveClass(/enhancia-theme-dark/);
  await expect(panel.locator('[data-role="status"]')).toHaveText('Not queued');
  await expect(panel.locator('[data-role="item-label"]')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(panel).toHaveCount(0);
  await expect(icon).toBeFocused();
  await icon.click();
  const reopenedPanel = page.locator('.enhancia-panel');
  await expect(reopenedPanel).toBeVisible();
  await reopenedPanel.locator('[data-role="close"]').click();
  await expect(reopenedPanel).toHaveCount(0);
  await expect(icon).toBeFocused();
  await icon.click();
  const activePanel = page.locator('.enhancia-panel');
  await expect(activePanel).toBeVisible();
  await expect(activePanel.locator('[data-role="status"]')).toHaveText('Not queued');
  await expect(icon.locator('svg.enhancia-brand-svg')).toBeVisible();
  await expect(activePanel.locator('.enhancia-panel-logo svg.enhancia-brand-svg')).toBeVisible();
  const pipelineSelect = activePanel.locator('select[data-role="pipeline"]');
  await expect(pipelineSelect.locator('option')).toHaveText(['Upscale Display']);
  const priorityCheckbox = activePanel.locator('input[data-role="priority"]');
  await expect(priorityCheckbox).not.toBeChecked();
  await expect(activePanel.locator('.enhancia-priority-field')).toContainText('Priority');
  await expect(activePanel.locator('select[data-role="priority"]')).toHaveCount(0);
  await expect(activePanel.locator('[data-role="pipeline-stages"]')).toHaveCount(0);
  await expect(activePanel.locator('.enhancia-pipeline-stages')).toHaveCount(0);
  await expect(activePanel.locator('.enhancia-stage-pill')).toHaveCount(0);
  const optionStyles = await pipelineSelect.locator('option').first().evaluate((option) => {
    const style = getComputedStyle(option);
    return { color: style.color, backgroundColor: style.backgroundColor };
  });
  expect(optionStyles.color).toBe('rgb(232, 237, 244)');
  expect(optionStyles.backgroundColor).toBe('rgb(28, 36, 48)');
  await expect(activePanel.locator('[data-role="add"]')).toHaveText('Add to queue');
  await expect(activePanel.locator('[data-role="add"]')).toBeEnabled();

  await pipelineSelect.selectOption('pipe_1');
  await priorityCheckbox.check();
  state.onPost = () => {
    const job = activeJob('item_1', 'movie-1');
    state.context = {
      ...state.context,
      item: { ...state.context.item, available_count: 0 },
      active_jobs: [job],
      last_job: job,
    };
  };

  await activePanel.locator('[data-role="add"]').click();
  await expect(activePanel.locator('[data-role="status"]')).toHaveText('Processing');
  await expect(activePanel.locator('[data-role="job-title"]')).toHaveText('Upscale Display');
  await expect(activePanel.locator('[data-role="job-subtitle"]')).toHaveText('Running');
  await expect(activePanel.locator('[data-role="priority-badge"]')).toBeVisible();
  await expect(activePanel.locator('[data-role="priority-badge"]')).toContainText('Priority');
  await expect(activePanel.locator('[data-role="priority-badge"] svg')).toBeVisible();
  await expect(activePanel.locator('[data-role="message"]')).toBeHidden();
  await expect(activePanel.locator('[data-role="add-section"]')).toBeHidden();
  await expect(activePanel.locator('[data-role="current-title"]')).toHaveText(
    'Processing now',
  );
  await expect(activePanel.locator('[data-role="cancel"]')).toHaveText('Cancel job');
  expect(
    await activePanel
      .locator('.enhancia-overall-progress .enhancia-progress-bar')
      .evaluate((element: HTMLElement) => element.style.width),
  ).toBe('42%');
  const etaLine = activePanel.locator('[data-role="eta"]');
  await expect(etaLine).not.toContainText('Overall');
  await expect(etaLine).toContainText('Remaining ~2m');
  await expect(etaLine).toContainText('Finishes ~');
  const stages = activePanel.locator('[data-role="stage"]');
  await expect(stages).toHaveCount(2);
  await expect(stages.nth(0)).toContainText('1. RealViformer');
  await expect(stages.nth(0)).toContainText('Running · 2m left');
  await expect(stages.nth(1)).toContainText('2. Subtitle converter');
  await expect(stages.nth(1)).toContainText('Pending');
  await expect(stages.nth(1)).not.toContainText('%');
  const stageArrows = activePanel.locator('[data-role="stage-arrow"]');
  await expect(stageArrows).toHaveCount(2);
  await expect(stageArrows.nth(0)).toBeHidden();
  await expect(stageArrows.nth(1)).toBeVisible();
  expect(
    await stages
      .nth(0)
      .locator('.enhancia-stage-progress-bar')
      .evaluate((element: HTMLElement) => element.style.width),
  ).toBe('42%');
  await expect(icon).toHaveClass(/enhancia-has-active/);
  await expect(icon.locator('.enhancia-icon-badge')).toHaveText('1');
  await expect(icon).toHaveAttribute('aria-label', 'Enhancia queue — 1 active job');
  await expect(
    activePanel.locator('.enhancia-overall-progress'),
  ).toHaveAttribute('role', 'progressbar');
  expect(state.posts).toEqual([
    { pipeline_id: 'pipe_1', queue: 'priority' },
  ]);

  // Completion is picked up by the panel's polling loop.
  state.context = {
    ...state.context,
    item: { ...state.context.item, available_count: 1 },
    active_jobs: [],
    last_job: activeJob('item_1', 'movie-1', {
      status: 'completed',
      percent: 100,
      queue: 'priority',
      jellyfin_delivery_state: 'delivered',
      jellyfin_delivery_progress: 100,
    }),
  };
  await expect(activePanel.locator('[data-role="status"]')).toHaveText('Completed', {
    timeout: 6_000,
  });
  await expect(activePanel.locator('[data-role="current-title"]')).toHaveText('Last job');
  await expect(
    activePanel.getByRole('heading', { name: 'Last job' }),
  ).toBeVisible();
  await expect(activePanel.locator('[data-role="job-title"]')).toHaveText('Upscale Display');
  await expect(activePanel.locator('[data-role="job-subtitle"]')).toHaveText('Completed');
  await expect(activePanel.locator('[data-role="priority-badge"]')).toBeVisible();
  await expect(activePanel.locator('[data-role="stages"]')).toBeHidden();
  await expect(activePanel.locator('[data-role="add-section"]')).toBeVisible();
  await expect(activePanel.locator('[data-role="add-title"]')).toHaveText('Add to queue');
  await expect(activePanel.locator('.enhancia-controls')).toBeVisible();
  await expect(activePanel.locator('[data-role="add"]')).toHaveText('Add to queue');
  await expect(activePanel.locator('[data-role="add"]')).toBeEnabled();
  await expect(icon).not.toHaveClass(/enhancia-has-active/);
});

test('Jellyfin plugin panel selects which Jellyfin source file to queue', async ({ page }) => {
  const state: PluginState = {
    posts: [],
    cancels: [],
    context: {
      item: {
        id: 'movie-source',
        type: 'Movie',
        label: 'Movie (2021)',
        mkv: true,
        queueable: true,
        reason: null,
        target_count: 1,
        skipped_count: 0,
        available_count: 1,
        sources: [
          {
            id: 'movie-source',
            name: 'Original',
            filename: 'Movie (2021).mkv',
            mkv: true,
            default: true,
            size: 120,
          },
          {
            id: 'enhanced-1',
            name: 'Enhanced',
            filename: 'Movie (2021) - Enhanced.mkv',
            mkv: true,
            default: false,
            size: 240,
          },
          {
            id: 'extras-1',
            name: 'Extras',
            filename: 'Extras.mp4',
            mkv: false,
            default: false,
            size: 60,
          },
        ],
      },
      pipelines: [
        {
          id: 'pipe_1',
          technical_name: 'upscale',
          display_name: 'Upscale Display',
          slug: 'upscale',
        },
      ],
      active_jobs: [],
      last_job: null,
    },
  };
  await openPluginFixture(page, state, 'movie-source');
  const { panel } = await openEnhanciaPanel(page);
  const sourceField = panel.locator('[data-role="source-field"]');
  const sourceSelect = panel.locator('select[data-role="source"]');
  await expect(sourceField).toBeVisible();
  await expect(sourceSelect.locator('option')).toHaveText([
    'Original',
    'Enhanced',
    'Extras (not MKV)',
  ]);
  await expect(sourceSelect.locator('option').nth(0)).toHaveAttribute(
    'title',
    'Movie (2021).mkv',
  );
  await expect(sourceSelect.locator('option').nth(1)).toHaveAttribute(
    'title',
    'Movie (2021) - Enhanced.mkv',
  );
  await expect(sourceSelect).toHaveValue('movie-source');
  await expect(sourceSelect.locator('option[value="extras-1"]')).toBeDisabled();

  await sourceSelect.selectOption('enhanced-1');
  await panel.locator('[data-role="add"]').click();
  await expect.poll(() => state.posts.length).toBe(1);
  await expect(panel.locator('[data-role="message"]')).toBeHidden();
  expect(state.posts).toEqual([
    { pipeline_id: 'pipe_1', queue: 'normal', source_id: 'enhanced-1' },
  ]);
});

test('Jellyfin plugin panel queues all MKV episodes of a series', async ({ page }) => {
  const state: PluginState = {
    posts: [],
    cancels: [],
    postResponse: { added: 2, item_ids: ['item_1', 'item_2'], skipped_active: 0 },
    context: {
      item: {
        id: 'series-1',
        type: 'Series',
        label: 'Test Show',
        mkv: true,
        queueable: true,
        reason: null,
        target_count: 2,
        skipped_count: 1,
        available_count: 2,
      },
      pipelines: [
        {
          id: 'pipe_1',
          technical_name: 'upscale',
          display_name: 'Upscale Display',
          slug: 'upscale',
        },
      ],
      active_jobs: [],
      last_job: null,
    },
  };
  await openPluginFixture(page, state, 'series-1');

  const { panel } = await openEnhanciaPanel(page);
  await expect(panel.locator('[data-role="status"]')).toHaveText('Not queued');
  await expect(panel.locator('[data-role="meta"]')).toHaveText(
    '2 MKV episodes · 1 non-MKV episode skipped',
  );
  await expect(panel.locator('[data-role="add"]')).toHaveText(
    'Add 2 episodes to the queue',
  );

  state.onPost = () => {
    const first = activeJob('item_1', 'episode-1', {
      label: 'Test Show S01E01.mkv',
      status: 'queued',
      queue: 'normal',
      percent: 0,
      stage_index: 1,
      stage_count: 1,
      stage_status: 'pending',
    });
    const second = activeJob('item_2', 'episode-2', {
      label: 'Test Show S01E02.mkv',
      status: 'queued',
      queue: 'normal',
      percent: 0,
      stage_index: 1,
      stage_count: 1,
      stage_status: 'pending',
    });
    state.context = {
      ...state.context,
      item: { ...state.context.item, available_count: 0 },
      active_jobs: [second, first],
      last_job: second,
    };
  };

  await panel.locator('[data-role="add"]').click();
  await expect(panel.locator('[data-role="status"]')).toHaveText('Processing 2 of 2');
  const queuedSecond = panel
    .locator('.enhancia-job-row')
    .filter({ hasText: 'Test Show S01E02.mkv' });
  await expect(queuedSecond.locator('[data-role="job-title"]')).toHaveText(
    'Test Show S01E02.mkv',
  );
  await expect(queuedSecond.locator('[data-role="job-subtitle"]')).toHaveText(
    'Queued · Upscale Display',
  );
  await expect(queuedSecond.locator('[data-role="priority-badge"]')).toBeHidden();
  await expect(queuedSecond.locator('[data-role="eta"]')).toBeHidden();
  await expect(queuedSecond.locator('.enhancia-overall-progress')).toBeHidden();
  await expect(queuedSecond.locator('[data-role="stages"]')).toBeHidden();
  const queuedFirst = panel
    .locator('.enhancia-job-row')
    .filter({ hasText: 'Test Show S01E01.mkv' });
  await expect(queuedFirst.locator('[data-role="job-subtitle"]')).toHaveText(
    'Queued · Upscale Display',
  );
  await expect(panel.locator('[data-role="message"]')).toBeHidden();
  await expect(panel.locator('[data-role="add-section"]')).toBeHidden();
  await expect(panel.locator('[data-role="current-title"]')).toHaveText(
    'Processing now',
  );
  expect(state.posts).toEqual([{ pipeline_id: 'pipe_1', queue: 'normal' }]);

  state.onCancel = (jobId) => {
    state.context = {
      ...state.context,
      item: { ...state.context.item, available_count: 1 },
      active_jobs: state.context.active_jobs.filter((job) => job.id !== jobId),
      last_job: state.context.active_jobs.find((job) => job.id !== jobId) ?? null,
    };
  };
  const firstEpisodeRow = panel
    .locator('.enhancia-job-row')
    .filter({ hasText: 'Test Show S01E01.mkv' });
  await firstEpisodeRow.locator('[data-role="cancel"]').click();
  const cancelButton = firstEpisodeRow.locator('[data-role="cancel"]');
  await expect(cancelButton).toHaveText('Confirm cancel');
  await expect(firstEpisodeRow.locator('[data-role="keep-job"]')).toBeVisible();
  await cancelButton.click();
  await expect(panel.locator('[data-role="message"]')).toBeHidden();
  await expect(panel.locator('[data-role="status"]')).toHaveText('Processing 1 of 2');
  await expect(panel.locator('[data-role="add-section"]')).toBeVisible();
  await expect(panel.locator('[data-role="add-title"]')).toHaveText('Add another job');
  await expect(panel.locator('[data-role="jobs"]')).not.toContainText('S01E01');
  await expect(panel.locator('[data-role="jobs"]')).toContainText('S01E02');
  await expect(panel.locator('[data-role="meta"]')).toContainText(
    '2 MKV episodes · 1 non-MKV episode skipped · 1 of 2 episodes already queued',
  );
  await expect(panel.locator('[data-role="add"]')).toHaveText(
    'Add 1 remaining episode to the queue',
  );
  expect(state.cancels).toEqual(['item_1']);
});

test('Jellyfin plugin panel cancels a running movie job', async ({ page }) => {
  const running = activeJob('item_run', 'movie-run', {
    queue: 'normal',
    status: 'running',
  });
  const state: PluginState = {
    posts: [],
    cancels: [],
    context: {
      item: {
        id: 'movie-run',
        type: 'Movie',
        label: 'Running Movie',
        mkv: true,
        queueable: true,
        reason: null,
        target_count: 1,
        skipped_count: 0,
        available_count: 0,
      },
      pipelines: [
        {
          id: 'pipe_1',
          technical_name: 'upscale',
          display_name: 'Upscale Display',
          slug: 'upscale',
        },
      ],
      active_jobs: [running],
      last_job: running,
    },
  };
  await openPluginFixture(page, state, 'movie-run');
  const { icon, panel } = await openEnhanciaPanel(page);
  await expect(panel.locator('[data-role="status"]')).toHaveText('Processing');
  await expect(panel.locator('[data-role="add-section"]')).toBeHidden();
  await expect(panel.locator('[data-role="current-title"]')).toHaveText(
    'Processing now',
  );
  await expect(panel.locator('[data-role="priority-badge"]')).toBeHidden();
  const cancelButton = panel.locator('[data-role="cancel"]');
  await expect(cancelButton).toHaveText('Cancel job');
  await expect(icon.locator('.enhancia-icon-badge')).toHaveText('1');
  state.onCancel = (jobId) => {
    const cancelled = activeJob(jobId, 'movie-run', {
      queue: 'normal',
      status: 'cancelled',
      percent: 100,
      can_cancel: false,
    });
    state.context = {
      ...state.context,
      item: { ...state.context.item, available_count: 1 },
      active_jobs: [],
      last_job: cancelled,
    };
  };
  await cancelButton.click();
  await expect(cancelButton).toHaveText('Confirm cancel');
  const keepButton = panel.locator('[data-role="keep-job"]');
  await expect(keepButton).toBeVisible();
  await keepButton.click();
  await expect(cancelButton).toHaveText('Cancel job');
  await expect(keepButton).toBeHidden();
  expect(state.cancels).toEqual([]);
  await cancelButton.click();
  await expect(cancelButton).toHaveText('Confirm cancel');
  await cancelButton.click();
  await expect(panel.locator('[data-role="message"]')).toBeHidden();
  await expect(panel.locator('[data-role="status"]')).toHaveText('Cancelled');
  await expect(panel.locator('[data-role="job-title"]')).toHaveText('Upscale Display');
  await expect(panel.locator('[data-role="job-subtitle"]')).toHaveText('Cancelled');
  await expect(panel.locator('[data-role="add-title"]')).toHaveText('Add to queue');
  await expect(panel.locator('[data-role="add"]')).toHaveText('Add to queue');
  await expect(panel.locator('[data-role="add"]')).toBeEnabled();
  await expect(icon).not.toHaveClass(/enhancia-has-active/);
  expect(state.cancels).toEqual(['item_run']);
});

test('Jellyfin plugin panel pauses and resumes an active job', async ({ page }) => {
  const running = activeJob('item_pause', 'movie-pause', {
    queue: 'normal',
    status: 'running',
  });
  const state: PluginState = {
    posts: [],
    cancels: [],
    pauses: [],
    resumes: [],
    context: {
      item: {
        id: 'movie-pause',
        type: 'Movie',
        label: 'Pause Movie',
        mkv: true,
        queueable: true,
        reason: null,
        target_count: 1,
        skipped_count: 0,
        available_count: 0,
      },
      pipelines: [
        {
          id: 'pipe_1',
          technical_name: 'upscale',
          display_name: 'Upscale Display',
          slug: 'upscale',
        },
      ],
      active_jobs: [running],
      last_job: running,
    },
  };
  state.onPause = () => {
    const paused = activeJob('item_pause', 'movie-pause', {
      queue: 'normal',
      status: 'paused',
      percent: 42,
      can_pause: false,
      can_resume: true,
      eta_seconds: null,
      eta_at: null,
    });
    state.context = { ...state.context, active_jobs: [paused], last_job: paused };
  };
  state.onResume = () => {
    const resumed = activeJob('item_pause', 'movie-pause', {
      queue: 'normal',
      status: 'running',
      percent: 42,
    });
    state.context = { ...state.context, active_jobs: [resumed], last_job: resumed };
  };
  await openPluginFixture(page, state, 'movie-pause');
  const { panel } = await openEnhanciaPanel(page);
  await expect(panel.locator('[data-role="pause"]')).toHaveText('Pause');
  await expect(panel.locator('[data-role="resume"]')).toBeHidden();
  await expect(panel.locator('[data-role="cancel"]')).toBeVisible();

  await panel.locator('[data-role="pause"]').click();
  await expect(panel.locator('[data-role="job-subtitle"]')).toHaveText('Paused');
  await expect(panel.locator('[data-role="pause"]')).toBeHidden();
  await expect(panel.locator('[data-role="resume"]')).toHaveText('Resume');
  await expect(panel.locator('[data-role="cancel"]')).toBeVisible();
  await expect(panel.locator('[data-role="message"]')).toBeHidden();
  expect(state.pauses).toEqual(['item_pause']);

  await panel.locator('[data-role="resume"]').click();
  await expect(panel.locator('[data-role="job-subtitle"]')).toHaveText('Running');
  await expect(panel.locator('[data-role="pause"]')).toHaveText('Pause');
  await expect(panel.locator('[data-role="resume"]')).toBeHidden();
  expect(state.resumes).toEqual(['item_pause']);
  expect(state.cancels).toEqual([]);
});

test('Jellyfin plugin panel shows failed stage progress and the error message', async ({
  page,
}) => {
  const failed = activeJob('item_failed', 'movie-failed', {
    status: 'failed',
    queue: 'priority',
    pipeline_name: 'FlashVSR x3 Native',
    percent: 50,
    stage_index: 2,
    stage_count: 2,
    error: 'no matching VobSub subtitle tracks to convert',
    stages: [
      {
        index: 0,
        worker: 'flashvsrplus',
        label: 'FlashVSR+',
        status: 'completed',
        percent: 100,
        eta_seconds: null,
        error: null,
      },
      {
        index: 1,
        worker: 'subtitleconverter',
        label: 'Subtitle converter',
        status: 'failed',
        percent: 0,
        eta_seconds: null,
        error: 'no matching VobSub subtitle tracks to convert',
      },
    ],
  });
  const state: PluginState = {
    posts: [],
    cancels: [],
    context: {
      item: {
        id: 'movie-failed',
        type: 'Movie',
        label: 'Failed Demo',
        mkv: true,
        queueable: true,
        reason: null,
        target_count: 1,
        skipped_count: 0,
        available_count: 1,
      },
      pipelines: [
        {
          id: 'pipe_1',
          technical_name: 'flashvsr-x3-native',
          display_name: 'FlashVSR x3 Native',
          slug: 'flashvsr-x3-native',
        },
      ],
      active_jobs: [],
      last_job: failed,
    },
  };
  await openPluginFixture(page, state, 'movie-failed');
  const { panel } = await openEnhanciaPanel(page);
  await expect(panel.locator('[data-role="status"]')).toHaveText('Failed');
  await expect(panel.locator('[data-role="job-title"]')).toHaveText('FlashVSR x3 Native');
  await expect(panel.locator('[data-role="priority-badge"]')).toBeVisible();
  await expect(panel.locator('[data-role="job-subtitle"]')).toHaveText('Failed');
  const stages = panel.locator('[data-role="stage"]');
  await expect(stages).toHaveCount(2);
  await expect(stages.nth(0)).toContainText('1. FlashVSR+');
  await expect(stages.nth(0)).toContainText('Done');
  await expect(stages.nth(0)).not.toContainText('%');
  await expect(stages.nth(1)).toContainText('2. Subtitle converter');
  await expect(stages.nth(1)).toContainText('Failed');
  await expect(panel.locator('.enhancia-job-error').filter({
    hasText: 'no matching VobSub subtitle tracks to convert',
  })).toBeVisible();
});

test('Jellyfin plugin panel surfaces Jellyfin delivery failure and progress', async ({
  page,
}) => {
  const delivering = activeJob('item_deliver', 'movie-deliver', {
    status: 'completed',
    percent: 100,
    queue: 'priority',
    jellyfin_delivery_state: 'uploading',
    jellyfin_delivery_progress: 42,
    can_cancel: false,
  });
  const state: PluginState = {
    posts: [],
    cancels: [],
    context: {
      item: {
        id: 'movie-deliver',
        type: 'Movie',
        label: 'Deliver Demo',
        mkv: true,
        queueable: true,
        reason: null,
        target_count: 1,
        skipped_count: 0,
        available_count: 1,
      },
      pipelines: [
        {
          id: 'pipe_1',
          technical_name: 'upscale',
          display_name: 'Upscale Display',
          slug: 'upscale',
        },
      ],
      active_jobs: [],
      last_job: delivering,
    },
  };
  await openPluginFixture(page, state, 'movie-deliver');
  const { panel } = await openEnhanciaPanel(page);
  await expect(panel.locator('[data-role="status"]')).toHaveText(
    'Delivering to Jellyfin',
  );
  await expect(panel.locator('[data-role="job-title"]')).toHaveText('Upscale Display');
  await expect(panel.locator('[data-role="priority-badge"]')).toBeVisible();
  await expect(panel.locator('[data-role="job-subtitle"]')).toHaveText(
    'Delivering to Jellyfin · 42%',
  );
  await expect(panel.locator('[data-role="stages"]')).toBeHidden();

  state.context = {
    ...state.context,
    last_job: activeJob('item_deliver', 'movie-deliver', {
      status: 'completed',
      percent: 100,
      queue: 'priority',
      jellyfin_delivery_state: 'failed',
      jellyfin_delivery_progress: 0,
      jellyfin_delivery_error: 'Jellyfin rejected upload (403).',
      can_cancel: false,
    }),
  };
  await expect(panel.locator('[data-role="status"]')).toHaveText(
    'Jellyfin delivery failed',
    {
      timeout: 6_000,
    },
  );
  await expect(panel.locator('[data-role="status"]')).toHaveClass(/enhancia-badge-error/);
  await expect(panel.locator('[data-role="job-subtitle"]')).toHaveText(
    'Completed · Jellyfin delivery failed',
  );
  await expect(panel.locator('[data-role="delivery-error"]')).toHaveText(
    'Jellyfin rejected upload (403).',
  );
  await expect(panel.locator('[data-role="delivery-error"]')).toHaveAttribute(
    'role',
    'alert',
  );
});

test('Jellyfin plugin panel shows non-MKV, request errors, and hides unsupported items', async ({
  page,
}) => {
  const state: PluginState = {
    posts: [],
    cancels: [],
    context: {
      item: {
        id: 'movie-mp4',
        type: 'Movie',
        label: 'Other Movie.mp4',
        mkv: false,
        queueable: false,
        reason: 'Only MKV files can be processed',
        target_count: 0,
        skipped_count: 0,
        available_count: 0,
      },
      pipelines: [
        {
          id: 'pipe_1',
          technical_name: 'upscale',
          display_name: 'Upscale Display',
          slug: 'upscale',
        },
      ],
      active_jobs: [],
      last_job: null,
    },
  };
  await openPluginFixture(page, state, 'movie-mp4');
  const { panel } = await openEnhanciaPanel(page);
  await expect(panel.locator('[data-role="status"]')).toHaveText('MKV only');
  await expect(panel.locator('[data-role="status"]')).toHaveClass(/enhancia-badge-warning/);
  await expect(panel.locator('[data-role="current-section"]')).toBeHidden();
  await expect(panel.locator('[data-role="add-title"]')).toHaveText('Cannot queue this item');
  await expect(panel.locator('[data-role="meta"]')).toHaveText(
    'Only MKV files can be processed',
  );
  await expect(panel.locator('.enhancia-controls')).toBeHidden();

  state.status = 503;
  state.errorDetail = 'Enhancia server URL is not configured.';
  await page.evaluate(() => {
    window.location.hash = '#/details?id=error-1';
  });
  const openedError = await openEnhanciaPanel(page);
  await expect(openedError.panel.locator('[data-role="message"]')).toHaveText(
    'Enhancia server URL is not configured.',
    { timeout: 5_000 },
  );
  await expect(openedError.panel.locator('.enhancia-controls')).toBeHidden();
  await expect(openedError.panel.locator('[data-role="add-title"]')).toHaveText(
    'Enhancia queue unavailable',
  );
  const retryButton = openedError.panel.locator('[data-role="retry"]');
  await expect(retryButton).toBeVisible();

  state.status = 200;
  state.context = {
    ...state.context,
    item: {
      id: 'error-1',
      type: 'Movie',
      label: 'Recovered Movie',
      mkv: true,
      queueable: true,
      reason: null,
      target_count: 1,
      skipped_count: 0,
      available_count: 1,
    },
  };
  await retryButton.click();
  await expect(openedError.panel.locator('[data-role="status"]')).toHaveText('Not queued');
  await expect(openedError.panel.locator('[data-role="add-title"]')).toHaveText('Add to queue');
  await expect(openedError.panel.locator('.enhancia-controls')).toBeVisible();
  await expect(openedError.panel.locator('[data-role="message"]')).toBeEmpty();
  await expect(retryButton).toBeHidden();

  state.context = {
    ...state.context,
    item: {
      id: 'person-1',
      type: 'Person',
      label: 'Some Person',
      mkv: false,
      queueable: false,
      reason: 'Only movies, TV shows and TV episodes can be queued',
      target_count: 0,
      skipped_count: 0,
      available_count: 0,
    },
  };
  await page.evaluate(() => {
    window.location.hash = '#/details?id=person-1';
  });
  await expect(page.locator('.enhancia-panel')).toHaveCount(0, { timeout: 5_000 });
  await expect(page.locator('.enhancia-detail-button')).toHaveCount(0);
});

test('Jellyfin plugin panel adapts to light theme and explains missing pipelines', async ({
  page,
}) => {
  const state: PluginState = {
    posts: [],
    cancels: [],
    context: {
      item: {
        id: 'movie-light',
        type: 'Movie',
        label: 'Light Movie',
        mkv: true,
        queueable: true,
        reason: null,
        target_count: 1,
        skipped_count: 0,
        available_count: 1,
      },
      pipelines: [],
      active_jobs: [],
      last_job: null,
    },
  };
  await openPluginFixture(page, state, 'movie-light', { dark: false });
  const { panel } = await openEnhanciaPanel(page);
  await expect(panel).not.toHaveClass(/enhancia-theme-dark/);
  await expect(panel.locator('[data-role="meta"]')).toHaveText(
    'No pipelines configured in Enhancia. Add one in Enhancia Setup → Pipelines.',
  );
  const addButton = panel.locator('[data-role="add"]');
  await expect(addButton).toBeDisabled();
  await expect(panel.locator('select[data-role="pipeline"]')).toBeDisabled();
  const panelStyles = await panel.evaluate((element) => {
    const style = getComputedStyle(element);
    return { color: style.color, backgroundColor: style.backgroundColor };
  });
  expect(panelStyles.color).toBe('rgb(31, 39, 51)');
  expect(panelStyles.backgroundColor).toContain('rgba(20, 30, 45');
  await expect(panel.locator('input[data-role="priority"]')).not.toBeChecked();
  await expect(panel.locator('.enhancia-priority-field')).toHaveCSS('color', 'rgb(31, 39, 51)');
});

test('Jellyfin plugin panel clears a stale polling error after recovery', async ({
  page,
}) => {
  const running = activeJob('item_stale', 'movie-stale', {
    queue: 'normal',
    status: 'running',
  });
  const state: PluginState = {
    posts: [],
    cancels: [],
    context: {
      item: {
        id: 'movie-stale',
        type: 'Movie',
        label: 'Stale Movie',
        mkv: true,
        queueable: true,
        reason: null,
        target_count: 1,
        skipped_count: 0,
        available_count: 0,
      },
      pipelines: [
        {
          id: 'pipe_1',
          technical_name: 'upscale',
          display_name: 'Upscale Display',
          slug: 'upscale',
        },
      ],
      active_jobs: [running],
      last_job: running,
    },
  };
  await openPluginFixture(page, state, 'movie-stale');
  const { panel } = await openEnhanciaPanel(page);
  await expect(panel.locator('[data-role="status"]')).toHaveText('Processing');

  state.status = 503;
  state.errorDetail = 'Temporary outage';
  await expect(panel.locator('[data-role="message"]')).toHaveText('Temporary outage', {
    timeout: 6_000,
  });

  state.status = 200;
  await expect(panel.locator('[data-role="message"]')).toBeEmpty({ timeout: 6_000 });
  await expect(panel.locator('[data-role="status"]')).toHaveText('Processing');
});

test('Jellyfin plugin panel uses glossary status labels', async ({ page }) => {
  const waiting = activeJob('item_wait', 'movie-wait', {
    status: 'waiting_schedule',
    queue: 'normal',
    wait_reason: 'outside time window',
  });
  const state: PluginState = {
    posts: [],
    cancels: [],
    context: {
      item: {
        id: 'movie-wait',
        type: 'Movie',
        label: 'Waiting Movie',
        mkv: true,
        queueable: true,
        reason: null,
        target_count: 1,
        skipped_count: 0,
        available_count: 0,
      },
      pipelines: [
        {
          id: 'pipe_1',
          technical_name: 'upscale',
          display_name: 'Upscale Display',
          slug: 'upscale',
        },
      ],
      active_jobs: [waiting],
      last_job: waiting,
    },
  };
  await openPluginFixture(page, state, 'movie-wait');
  const { panel } = await openEnhanciaPanel(page);
  await expect(panel.locator('[data-role="job-subtitle"]')).toHaveText(
    'Waiting schedule · Outside time window',
  );
});

test('Jellyfin plugin panel clears resolved action errors on fresh refresh', async ({
  page,
}) => {
  const running = activeJob('item_action_err', 'movie-action-err', {
    queue: 'normal',
    status: 'running',
  });
  const state: PluginState = {
    posts: [],
    cancels: [],
    context: {
      item: {
        id: 'movie-action-err',
        type: 'Movie',
        label: 'Action Error Movie',
        mkv: true,
        queueable: true,
        reason: null,
        target_count: 1,
        skipped_count: 0,
        available_count: 0,
      },
      pipelines: [
        {
          id: 'pipe_1',
          technical_name: 'upscale',
          display_name: 'Upscale Display',
          slug: 'upscale',
        },
      ],
      active_jobs: [running],
      last_job: running,
    },
  };
  await openPluginFixture(page, state, 'movie-action-err');
  const { panel } = await openEnhanciaPanel(page);
  state.actionStatus = 503;
  state.actionErrorDetail = 'Pause rejected by server';
  await panel.locator('[data-role="pause"]').click();
  const message = panel.locator('[data-role="message"]');
  await expect(message).toHaveText('Pause rejected by server');
  await expect(message).toHaveAttribute('role', 'alert');
  await expect(panel.locator('[data-role="pause"]')).toHaveText('Pause');
  state.actionStatus = undefined;
  await expect(message).toBeEmpty({ timeout: 6_000 });
  await expect(message).toHaveAttribute('role', 'status');
  await expect(panel.locator('[data-role="pause"]')).toHaveText('Pause');
});

test('Jellyfin plugin panel keeps a newer add request busy when an older one settles', async ({
  page,
}) => {
  const makeContext = (itemId: string, label: string): PluginContext => ({
    item: {
      id: itemId,
      type: 'Movie',
      label,
      mkv: true,
      queueable: true,
      reason: null,
      target_count: 1,
      skipped_count: 0,
      available_count: 1,
    },
    pipelines: [
      {
        id: 'pipe_1',
        technical_name: 'upscale',
        display_name: 'Upscale Display',
        slug: 'upscale',
      },
    ],
    active_jobs: [],
    last_job: null,
  });
  const contexts: Record<string, PluginContext> = {
    'movie-race-a': makeContext('movie-race-a', 'Race Movie A'),
    'movie-race-b': makeContext('movie-race-b', 'Race Movie B'),
  };
  const state: PluginState = {
    posts: [],
    cancels: [],
    context: contexts['movie-race-a'],
    contextForItem: (itemId) => contexts[itemId] ?? contexts['movie-race-a'],
    holdPosts: true,
  };
  await openPluginFixture(page, state, 'movie-race-a');
  const { panel } = await openEnhanciaPanel(page);
  const addButton = panel.locator('[data-role="add"]');
  await addButton.click();
  await expect(addButton).toHaveText('Adding…');
  await expect.poll(() => state.pendingPosts?.length ?? 0).toBe(1);

  await page.evaluate(() => {
    window.location.hash = '#/details?id=movie-race-b';
  });
  await expect(page.locator('.enhancia-panel')).toHaveCount(0);
  await expect(page.locator('.enhancia-detail-button')).toBeVisible();
  await page.evaluate(() => {
    window.location.hash = '#/details?id=movie-race-a';
  });
  await expect(page.locator('.enhancia-detail-button')).toBeVisible();
  const reopened = await openEnhanciaPanel(page);
  const reopenedAdd = reopened.panel.locator('[data-role="add"]');
  await expect(reopenedAdd).toBeEnabled();
  await reopenedAdd.click();
  await expect(reopenedAdd).toHaveText('Adding…');
  await expect.poll(() => state.pendingPosts?.length ?? 0).toBe(2);
  expect(state.posts).toHaveLength(2);

  state.pendingPosts![0]();
  await page.waitForTimeout(250);
  await expect(reopenedAdd).toHaveText('Adding…');
  await expect(reopenedAdd).toBeDisabled();

  state.pendingPosts![1]();
  await expect(reopenedAdd).toBeEnabled({ timeout: 4_000 });
  await expect(reopenedAdd).toHaveText('Add to queue');
});

test('Jellyfin plugin panel ignores a stale job action completion after navigation', async ({
  page,
}) => {
  const makeContext = (itemId: string, jobId: string): PluginContext => {
    const job = activeJob(jobId, itemId, { queue: 'normal', status: 'running' });
    return {
      item: {
        id: itemId,
        type: 'Movie',
        label: 'Action Race ' + jobId,
        mkv: true,
        queueable: true,
        reason: null,
        target_count: 1,
        skipped_count: 0,
        available_count: 0,
      },
      pipelines: [
        {
          id: 'pipe_1',
          technical_name: 'upscale',
          display_name: 'Upscale Display',
          slug: 'upscale',
        },
      ],
      active_jobs: [job],
      last_job: job,
    };
  };
  const contexts: Record<string, PluginContext> = {
    'movie-action-race-a': makeContext('movie-action-race-a', 'job_race_a'),
    'movie-action-race-b': makeContext('movie-action-race-b', 'job_race_b'),
  };
  const state: PluginState = {
    posts: [],
    cancels: [],
    pauses: [],
    context: contexts['movie-action-race-a'],
    contextForItem: (itemId) =>
      contexts[itemId] ?? contexts['movie-action-race-a'],
    holdActions: true,
  };
  await openPluginFixture(page, state, 'movie-action-race-a');
  const { panel } = await openEnhanciaPanel(page);
  const pauseButton = panel.locator('[data-role="pause"]');
  await pauseButton.click();
  await expect(pauseButton).toHaveText('Pausing…');
  await expect(pauseButton).toBeDisabled();
  await expect.poll(() => state.pendingActions?.length ?? 0).toBe(1);

  await page.evaluate(() => {
    window.location.hash = '#/details?id=movie-action-race-b';
  });
  await expect(page.locator('.enhancia-panel')).toHaveCount(0);
  await page.evaluate(() => {
    window.location.hash = '#/details?id=movie-action-race-a';
  });
  await expect(page.locator('.enhancia-detail-button')).toBeVisible();
  const reopened = await openEnhanciaPanel(page);
  const reopenedPause = reopened.panel.locator('[data-role="pause"]');
  await expect(reopenedPause).toBeEnabled();
  await reopenedPause.click();
  await expect(reopenedPause).toHaveText('Pausing…');
  await expect.poll(() => state.pendingActions?.length ?? 0).toBe(2);

  state.pendingActions![0]();
  await page.waitForTimeout(250);
  await expect(reopenedPause).toHaveText('Pausing…');
  await expect(reopenedPause).toBeDisabled();

  state.pendingActions![1]();
  await expect(reopenedPause).toHaveText('Pause', { timeout: 4_000 });
  await expect(reopenedPause).toBeEnabled();
  expect(state.pauses).toEqual(['job_race_a', 'job_race_a']);
});
