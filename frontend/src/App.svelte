<script lang="ts">
  import { onMount } from 'svelte';
  import ComparisonViewer from './lib/components/ComparisonViewer.svelte';
  import {
    activeView,
    appState,
    closeCompare,
    compareRequest,
    connectEvents,
    connectionError,
  } from './lib/stores';
  import AddView from './views/AddView.svelte';
  import HistoryView from './views/HistoryView.svelte';
  import PipelinesView from './views/PipelinesView.svelte';
  import PreviewsView from './views/PreviewsView.svelte';
  import QueueView from './views/QueueView.svelte';
  import SettingsView from './views/SettingsView.svelte';

  const navItems = [
    { id: 'pipelines', label: 'Pipelines', icon: '⚙' },
    { id: 'add', label: 'Add', icon: '＋' },
    { id: 'queue', label: 'Queue', icon: '☰' },
    { id: 'history', label: 'History', icon: '◷' },
    { id: 'previews', label: 'Previews', icon: '◧' },
    { id: 'settings', label: 'Settings', icon: '⚙︎' },
  ];

  $: state = $appState;
  $: stateActiveCount = state
    ? state.items.filter(
        (item) => item.kind === 'full' && !['completed', 'failed', 'cancelled'].includes(item.status),
      ).length
    : 0;
  $: previewCount = state
    ? state.items.filter(
        (item) => item.kind === 'preview' && !['completed', 'failed', 'cancelled'].includes(item.status),
      ).length
    : 0;
  $: activeCount = stateActiveCount + previewCount;

  onMount(() => connectEvents());
</script>

<div class="app-shell">
  <aside class="sidebar">
    <div class="brand">
      <span class="brand-mark">◐</span>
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
          class:active={$activeView === item.id}
          onclick={() => activeView.set(item.id)}
        >
          <span class="nav-icon">{item.icon}</span>
          <span>{item.label}</span>
          {#if item.id === 'queue' && activeCount > 0}
            <span class="nav-count">{activeCount}</span>
          {/if}
        </button>
      {/each}
    </nav>
    {#if state}
      <div class="sidebar-footer">
        <div class="muted small">Queue</div>
        <div class="queue-summary">
          <span>Full: {stateActiveCount}</span>
          <span>Preview: {previewCount}</span>
        </div>
        <div class="muted small">Workers</div>
        {#each state.workers as worker}
          <div class="worker-status-row">
            <span class={`health-dot ${state.worker_health[worker.id] ? 'online' : 'offline'}`}></span>
            <span class="small">{worker.label}</span>
          </div>
        {/each}
      </div>
    {/if}
  </aside>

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
      {#if $activeView === 'pipelines'}
        <PipelinesView state={state} />
      {:else if $activeView === 'add'}
        <AddView state={state} />
      {:else if $activeView === 'queue'}
        <QueueView state={state} />
      {:else if $activeView === 'history'}
        <HistoryView state={state} />
      {:else if $activeView === 'previews'}
        <PreviewsView state={state} />
      {:else if $activeView === 'settings'}
        <SettingsView state={state} />
      {/if}
    {/if}
  </main>
</div>

{#if $compareRequest}
  <ComparisonViewer
    left="{$compareRequest.left}"
    right={$compareRequest.right}
    leftLabel={$compareRequest.leftLabel}
    rightLabel={$compareRequest.rightLabel}
    leftOffset={$compareRequest.leftOffset ?? 0}
    rightOffset={$compareRequest.rightOffset ?? 0}
    onclose={closeCompare}
  />
{/if}
