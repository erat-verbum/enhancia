<script lang="ts">
  import { onMount } from 'svelte';
  import ComparisonViewer from './lib/components/ComparisonViewer.svelte';
  import Icon from './lib/components/Icon.svelte';
  import ItemInspector from './lib/components/ItemInspector.svelte';
  import WorkComposer from './lib/components/WorkComposer.svelte';
  import { buildCompareOptions } from './lib/compare';
  import { initRouter, navigate, navigateView, route, type CompareRoute } from './lib/router';
  import { describeSchedule } from './lib/schedule';
  import { appState, closeCompare, compareRequest, connectEvents, connectionError } from './lib/stores';
  import { isTerminal } from './lib/format';
  import type { Item } from './lib/types';
  import MediaView from './views/MediaView.svelte';
  import SetupView from './views/SetupView.svelte';
  import WorkView from './views/WorkView.svelte';

  const navItems = [
    { id: 'work', label: 'Jobs', icon: 'jobs' },
    { id: 'media', label: 'Media', icon: 'library' },
    { id: 'setup', label: 'Setup', icon: 'settings' },
  ] as const;

  let now = new Date();
  let statusOpen: 'schedule' | 'workers' | null = null;
  let composerMode: 'full' | 'preview' = 'full';
  let composerSource: string | null = null;

  $: state = $appState;
  $: activeFullCount = state
    ? state.items.filter((item) => item.kind === 'full' && !isTerminal(item.status)).length
    : 0;
  $: activePreviewCount = state
    ? state.items.filter((item) => item.kind === 'preview' && !isTerminal(item.status)).length
    : 0;
  $: activeCount = activeFullCount + activePreviewCount;
  $: onlineWorkers = state
    ? state.workers.filter((worker) => state.worker_health[worker.id]).length
    : 0;
  $: scheduleSummary = state ? describeSchedule(state.settings, now) : null;
  $: inspectedItem =
    state && $route.itemId
      ? state.items.find((item) => item.id === $route.itemId) ?? null
      : null;
  $: compareChoices = state ? buildCompareOptions(state) : [];
  $: composerMode = $route.previewNew && !$route.newJob ? 'preview' : 'full';
  $: composerSource =
    composerMode === 'preview'
      ? ($route.previewSource ?? $route.jobSource)
      : $route.jobSource;

  $: if (state && $route.itemId && !state.items.some((item) => item.id === $route.itemId)) {
    navigate({ itemId: null }, { replace: true });
  }

  onMount(() => {
    const stopStream = connectEvents();
    const stopRouter = initRouter();
    const timer = setInterval(() => {
      now = new Date();
    }, 30_000);
    return () => {
      stopStream();
      stopRouter();
      clearInterval(timer);
    };
  });

  function openComposer() {
    statusOpen = null;
    navigate({
      newJob: true,
      previewNew: false,
      jobSource: null,
      previewSource: null,
      compare: null,
      itemId: null,
    });
  }

  function closeComposer() {
    navigate(
      { newJob: false, previewNew: false, jobSource: null, previewSource: null },
      { replace: true },
    );
  }

  function openSettings() {
    statusOpen = null;
    navigate({
      view: 'setup',
      setupTab: 'settings',
      compare: null,
      itemId: null,
      pipelineNew: false,
      newJob: false,
      previewNew: false,
      jobSource: null,
      previewSource: null,
    });
  }

  function updateCompare(next: CompareRoute) {
    navigate({ compare: next });
  }

  function workerActivity(workerId: string): { item: Item; stageIndex: number; percent: number } | null {
    if (!state) return null;
    for (const item of state.items) {
      if (isTerminal(item.status)) continue;
      const stage = item.stages[item.stage_index];
      if (!stage || stage.worker !== workerId) continue;
      if (['completed', 'failed', 'queued', 'pending'].includes(stage.status)) continue;
      return { item, stageIndex: item.stage_index, percent: item.percent };
    }
    return null;
  }
</script>

<svelte:window
  onclick={(event) => {
    if (
      statusOpen &&
      !(event.target as HTMLElement | null)?.closest('.topbar-status')
    ) {
      statusOpen = null;
    }
  }}
  onkeydown={(event) => {
    if (event.key === 'Escape' && statusOpen) statusOpen = null;
  }}
/>

<div class="app-shell">
  <aside class="sidebar">
    <div class="brand">
      <span class="brand-mark"><Icon name="brand" size={26} /></span>
      <div>
        <strong>enhancia</strong>
        <span class="muted small">orchestrator</span>
      </div>
    </div>
    <nav>
      {#each navItems as item}
        <button
          type="button"
          class="nav-button"
          class:active={$route.view === item.id}
          onclick={() => navigateView(item.id)}
        >
          <span class="nav-icon"><Icon name={item.icon} size={18} /></span>
          <span>{item.label}</span>
          {#if item.id === 'work' && activeCount > 0}
            <span class="nav-count">{activeCount}</span>
          {/if}
        </button>
      {/each}
    </nav>
  </aside>

  <div class="main-shell">
    <header class="topbar">
      <div class="topbar-status">
        {#if state && scheduleSummary}
          <div class="status-anchor">
            <button
              type="button"
              class="status-chip schedule-chip {scheduleSummary.tone}"
              title={scheduleSummary.detail}
              aria-haspopup="dialog"
              aria-expanded={statusOpen === 'schedule'}
              onclick={() => (statusOpen = statusOpen === 'schedule' ? null : 'schedule')}
            >
              <span class="schedule-dot"></span>
              Schedule: {scheduleSummary.label}
            </button>
            {#if statusOpen === 'schedule'}
              <div class="status-popover" role="dialog" aria-label="Schedule status">
                <strong>Schedule: {scheduleSummary.label}</strong>
                <p class="muted small">{scheduleSummary.detail}</p>
                <p class="muted small">
                  Normal-queue stages follow the windows; priority jobs and preview renders
                  always bypass them.
                </p>
                <button type="button" class="secondary small" onclick={openSettings}>
                  Schedule settings
                </button>
              </div>
            {/if}
          </div>
          <div class="status-anchor">
            <button
              type="button"
              class={`status-chip ${onlineWorkers === state.workers.length ? 'ok' : onlineWorkers === 0 ? 'bad' : 'warn'}`}
              title="Worker health"
              aria-haspopup="dialog"
              aria-expanded={statusOpen === 'workers'}
              onclick={() => (statusOpen = statusOpen === 'workers' ? null : 'workers')}
            >
              <span class={`health-dot ${onlineWorkers > 0 ? 'online' : 'offline'}`}></span>
              Workers {onlineWorkers}/{state.workers.length}
            </button>
            {#if statusOpen === 'workers'}
              <div class="status-popover" role="dialog" aria-label="Worker status">
                <strong>Workers</strong>
                <div class="popover-worker-list">
                  {#each state.workers as worker}
                    {@const active = workerActivity(worker.id)}
                    <div class="popover-worker">
                      <span
                        class={`health-dot ${state.worker_health[worker.id] ? 'online' : 'offline'}`}
                      ></span>
                      <div class="popover-worker-copy">
                        <strong>{worker.label}</strong>
                        {#if active && state.worker_health[worker.id]}
                          <span class="muted small truncate">
                            {active.item.label} · stage {active.stageIndex + 1} · {Math.round(
                              active.percent,
                            )}%
                          </span>
                        {:else if !state.worker_health[worker.id]}
                          <span class="offline-copy">Offline</span>
                        {:else}
                          <span class="muted small">Idle</span>
                        {/if}
                      </div>
                    </div>
                  {/each}
                </div>
                <button type="button" class="secondary small" onclick={openSettings}>
                  Worker settings
                </button>
              </div>
            {/if}
          </div>
          <button
            type="button"
            class="status-chip"
            title={`${activeFullCount} full-run jobs and ${activePreviewCount} preview renders active`}
            onclick={() => {
              statusOpen = null;
              navigateView('work');
            }}
          >
            <span class={`health-dot ${activeCount > 0 ? 'online' : 'offline'}`}></span>
            {activeCount} active
          </button>
        {:else}
          <span class="muted small">Connecting…</span>
        {/if}
      </div>

      <button type="button" class="primary new-trigger" onclick={openComposer}>
        <Icon name="add" size={15} />
        <span>New job</span>
      </button>
    </header>

    <main class="main-content">
      {#if state && $connectionError}
        <div class="connection-banner" role="alert">{$connectionError}</div>
      {/if}
      {#if !state}
        <div class="loading-screen">
          <div class="spinner"></div>
          <p>{$connectionError ?? 'Connecting to enhancia-server…'}</p>
        </div>
      {:else}
        {#if $route.view === 'work'}
          <WorkView {state} />
        {:else if $route.view === 'media'}
          <MediaView {state} />
        {:else if $route.view === 'setup'}
          <SetupView {state} />
        {/if}
      {/if}
    </main>
  </div>
</div>

{#if state && ($route.newJob || $route.previewNew)}
  <WorkComposer
    {state}
    initialMode={composerMode}
    initialSource={composerSource}
    initialJellyfinLibrary={$route.jellyfinLibrary}
    onClose={closeComposer}
  />
{/if}

{#if state && inspectedItem}
  {#key inspectedItem.id}
    <ItemInspector
      item={inspectedItem}
      {state}
      onClose={() => navigate({ itemId: null }, { replace: true })}
      onSaved={() => navigate({ itemId: null }, { replace: true })}
    />
  {/key}
{/if}

{#if $compareRequest}
  <ComparisonViewer
    left={$compareRequest.left}
    right={$compareRequest.right}
    leftLabel={$compareRequest.leftLabel}
    rightLabel={$compareRequest.rightLabel}
    leftOffset={$compareRequest.leftOffset}
    rightOffset={$compareRequest.rightOffset}
    choices={compareChoices}
    onclose={closeCompare}
    onchange={updateCompare}
  />
{/if}

<style>
  .status-anchor {
    position: relative;
    display: inline-flex;
  }

  .status-popover {
    position: absolute;
    top: calc(100% + 0.45rem);
    left: 0;
    z-index: 50;
    width: min(340px, calc(100vw - 2rem));
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 0.5rem;
    padding: 0.7rem 0.75rem;
    background: var(--bg-elevated);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    box-shadow: 0 18px 50px rgba(0, 0, 0, 0.5);
  }

  .status-popover p {
    margin: 0;
  }

  .popover-worker-list {
    display: flex;
    flex-direction: column;
    gap: 0.55rem;
    width: 100%;
  }

  .popover-worker {
    display: flex;
    align-items: flex-start;
    gap: 0.5rem;
    min-width: 0;
  }

  .popover-worker .health-dot {
    margin-top: 0.32rem;
    flex-shrink: 0;
  }

  .popover-worker-copy {
    display: flex;
    flex-direction: column;
    gap: 0.05rem;
    min-width: 0;
    line-height: 1.35;
  }

  .offline-copy {
    color: #f08a8a;
    font-size: 0.78rem;
  }

  @media (max-width: 720px) {
    .topbar-status {
      position: relative;
    }

    .status-anchor {
      position: static;
    }

    .status-popover {
      top: calc(100% + 0.4rem);
      left: 0;
      width: min(350px, calc(100vw - 1.5rem));
      max-height: 65vh;
      max-height: 65dvh;
      overflow-y: auto;
    }
  }
</style>
