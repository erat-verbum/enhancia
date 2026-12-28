<script lang="ts">
  import { pipelineDisplayName } from '../compare';
  import {
    deliveryStatusLabel,
    formatDateTime,
    formatDuration,
    isTerminal,
    pipelineLabel,
    statusLabel,
    waitReasonLabel,
  } from '../format';
  import type { ActionMenuItem, Item } from '../types';
  import ActionMenu from './ActionMenu.svelte';

  export let item: Item;
  export let variant: 'queue' | 'history' | 'candidate' = 'queue';
  export let menuItems: ActionMenuItem[] = [];
  export let onOpen: () => void = () => {};
  export let onSelect: () => void = () => {};
  export let selected = false;
  export let busy = false;
  export let onAction: (name: 'pause' | 'resume' | 'cancel') => void = () => {};
  export let onDragStart: ((event: DragEvent) => void) | null = null;
  export let onDragEnd: (() => void) | null = null;
  export let onDragOver: ((event: DragEvent) => void) | null = null;
  export let onDrop: ((event: DragEvent, after: boolean) => void) | null = null;

  const activeStatuses = new Set<string>([
    'running',
    'downloading',
    'paused',
    'preempted',
  ]);

  $: terminal = isTerminal(item.status);
  $: movable =
    variant === 'queue' &&
    item.kind === 'full' &&
    (item.status === 'queued' || item.status === 'waiting_schedule');
  $: waitReason = waitReasonLabel(item.wait_reason);
  $: showWait =
    waitReason.length > 0 &&
    waitReason.toLowerCase() !== statusLabel(item.status).trim().toLowerCase();
  $: showProgress =
    variant !== 'history' &&
    !terminal &&
    (item.percent > 0 || activeStatuses.has(item.status));
  $: pausedFill = item.status === 'paused' || item.status === 'waiting_schedule';
  $: percent = Math.max(0, Math.min(100, item.percent));
  $: hasActions =
    menuItems.length > 0 ||
    (variant === 'queue' && (item.can_pause || item.can_resume));

  function handleDragStart(event: DragEvent) {
    onDragStart?.(event);
  }

  function handleDragEnd() {
    onDragEnd?.();
  }

  function handleDragOver(event: DragEvent) {
    onDragOver?.(event);
  }

  function handleDrop(event: DragEvent) {
    const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
    onDrop?.(event, event.clientY > rect.top + rect.height / 2);
  }

  function handleCandidateKeydown(event: KeyboardEvent) {
    if (event.target !== event.currentTarget) return;
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      onSelect();
    }
  }

  function stopAndAct(event: MouseEvent, name: 'pause' | 'resume' | 'cancel') {
    event.stopPropagation();
    onAction(name);
  }
</script>

{#if variant === 'candidate'}
  <div
    class="work-row preview-render-row"
    class:active={selected}
    role="button"
    tabindex="0"
    aria-busy={busy ? 'true' : undefined}
    onclick={onSelect}
    onkeydown={handleCandidateKeydown}
  >
    <div class="row-head">
      <strong class="row-title truncate">{item.label}</strong>
      <span class={`badge status-${item.status}`}>{statusLabel(item.status)}</span>
      {#if !terminal}
        <span class="percent muted small">{Math.round(item.percent)}%</span>
      {/if}
    </div>
    <button
      type="button"
      class="pipeline-link"
      title="View pipeline stages and options"
      onclick={(event) => {
        event.stopPropagation();
        onOpen();
      }}
    >
      {pipelineDisplayName(item)}
    </button>
    {#if showWait}<span class="wait-reason">{waitReason}</span>{/if}
    {#if showProgress}
      <div class="progress-track">
        <div
          class="progress-fill"
          class:paused-fill={pausedFill}
          style={`width: ${percent}%`}
        ></div>
      </div>
    {/if}
    {#if item.error}<p class="error small">{item.error}</p>{/if}
    {#if hasActions}
      <div class="row-actions">
        {#if menuItems.length > 0}
          <ActionMenu items={menuItems} label={`Actions for ${item.label}`} />
        {/if}
      </div>
    {/if}
  </div>
{:else if variant === 'history'}
  <article class="panel work-row history-card" data-item-id={item.id} aria-busy={busy ? 'true' : undefined}>
    <div class="row-head">
      <button type="button" class="work-row-open history-open" onclick={onOpen}>
        <strong class="row-title truncate">{item.label}</strong>
        <span class={`badge status-${item.status}`}>{statusLabel(item.status)}</span>
        {#if item.jellyfin_delivery_state && item.jellyfin_delivery_state !== 'none'}
          <span
            class={`jellyfin-delivery-chip ${item.jellyfin_delivery_state}`}
            title={item.jellyfin_delivery_error ??
              item.jellyfin_delivery_path ??
              deliveryStatusLabel(item.jellyfin_delivery_state)}
          >
            {deliveryStatusLabel(item.jellyfin_delivery_state)}
          </span>
        {/if}
        {#if showWait}<span class="wait-reason">{waitReason}</span>{/if}
        <span class="history-pipeline truncate">{pipelineLabel(item.pipeline_snapshot)}</span>
        {#if item.queue}<span class="history-queue">{item.queue}</span>{/if}
        <span class="history-time">{formatDateTime(item.finished_at ?? item.updated_at)}</span>
      </button>
      {#if hasActions}
        <div class="row-actions">
          {#if menuItems.length > 0}
            <ActionMenu items={menuItems} label={`Actions for ${item.label}`} />
          {/if}
        </div>
      {/if}
    </div>
    <div class="history-paths">
      <span class="truncate" title={item.source_relpath}><code>{item.source_relpath}</code></span>
      <span class="arrow">→</span>
      <span class="truncate" title={item.output_relpath}><code>{item.output_relpath}</code></span>
    </div>
    {#if item.error}<p class="error small">{item.error}</p>{/if}
  </article>
{:else}
  <article
    data-item-id={item.id}
    class="work-row queue-card"
    class:draggable={movable}
    class:active-card={item.status === 'running'}
    draggable={movable}
    aria-busy={busy ? 'true' : undefined}
    ondragstart={onDragStart ? handleDragStart : undefined}
    ondragend={onDragEnd ? handleDragEnd : undefined}
    ondragover={onDragOver ? handleDragOver : undefined}
    ondrop={onDrop ? handleDrop : undefined}
  >
    <div class="row-head">
      <button type="button" class="work-row-open" onclick={onOpen}>
        <span class="card-title">
          {#if movable}
            <span class="drag-handle" title="Drag to reorder" aria-hidden="true">⋮⋮</span>
          {/if}
          <strong class="row-title truncate">{item.label}</strong>
        </span>
        <span class={`badge status-${item.status}`}>{statusLabel(item.status)}</span>
        {#if showWait}<span class="wait-reason">{waitReason}</span>{/if}
      </button>
      {#if hasActions}
        <div class="row-actions">
          {#if item.can_pause}
            <button
              type="button"
              class="secondary small"
              onclick={(event) => stopAndAct(event, 'pause')}
            >
              Pause
            </button>
          {/if}
          {#if item.can_resume}
            <button
              type="button"
              class="secondary small"
              onclick={(event) => stopAndAct(event, 'resume')}
            >
              Resume
            </button>
          {/if}
          {#if menuItems.length > 0}
            <ActionMenu items={menuItems} label={`Actions for ${item.label}`} />
          {/if}
        </div>
      {/if}
    </div>
    <div class="row-meta card-meta card-summary">
      {#if item.kind === 'full'}
        <span>{pipelineLabel(item.pipeline_snapshot)}</span>
      {:else}
        <span>{item.pipeline_snapshot.stages.map((stage) => stage.worker).join(' → ')}</span>
      {/if}
      <span>Stage {Math.min(item.stage_index + 1, item.stages.length)}/{item.stages.length}</span>
      {#if item.jellyfin_delivery_state === 'scheduled'}
        <span>Jellyfin on completion</span>
      {/if}
      {#if item.status === 'downloading' && item.download_progress > 0}
        <span>Download {Math.round(item.download_progress)}%</span>
      {/if}
      {#if item.eta_seconds !== null}<span>ETA {formatDuration(item.eta_seconds)}</span>{/if}
    </div>
    {#if showProgress}
      <div class="progress-track">
        <div
          class="progress-fill"
          class:paused-fill={pausedFill}
          style={`width: ${percent}%`}
        ></div>
      </div>
    {/if}
    {#if item.error}<p class="error small">{item.error}</p>{/if}
  </article>
{/if}

<style>
  .work-row {
    display: flex;
    flex-direction: column;
    gap: 0.38rem;
    min-width: 0;
    padding: 0.55rem 0.65rem;
    background: #11161d;
    border: 1px solid var(--border-soft);
    border-radius: var(--radius-sm);
  }

  .work-row.queue-card.draggable {
    cursor: grab;
  }

  .work-row.queue-card.draggable:active {
    cursor: grabbing;
  }

  .work-row.queue-card.active-card {
    border-color: rgba(105, 167, 255, 0.45);
  }

  .work-row.history-card {
    gap: 0.4rem;
    padding: 0.6rem 0.7rem;
    background: var(--panel);
  }

  .work-row.history-card:hover {
    border-color: #2f3d4f;
  }

  .row-head {
    display: flex;
    align-items: center;
    gap: 0.45rem;
    min-width: 0;
  }

  .work-row-open {
    flex: 1 1 auto;
    display: flex;
    align-items: center;
    justify-content: flex-start;
    flex-wrap: wrap;
    gap: 0.4rem 0.5rem;
    min-width: 0;
    min-height: 24px;
    padding: 0.05rem 0.1rem;
    text-align: left;
    color: var(--text);
    background: transparent;
    border-color: transparent;
    font-weight: 500;
  }

  .work-row-open:hover:not(:disabled) {
    color: var(--accent);
    background: transparent;
    border-color: transparent;
  }

  .row-title {
    min-width: 0;
    font-weight: 600;
  }

  .card-title {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    min-width: 0;
  }

  .drag-handle {
    color: var(--text-muted);
    cursor: grab;
    letter-spacing: -2px;
    font-size: 0.9rem;
  }

  .wait-reason {
    padding: 0.05rem 0.42rem;
    border-radius: 999px;
    background: var(--warning-soft);
    color: var(--warning);
    font-size: 0.72rem;
    line-height: 1.35;
    white-space: nowrap;
  }

  .row-meta {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.2rem 0.55rem;
    min-width: 0;
    color: var(--text-muted);
    font-size: 0.77rem;
  }

  .row-actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.35rem;
    flex-shrink: 0;
  }

  .history-open {
    flex: 1 1 320px;
  }

  .history-pipeline {
    flex: 0 1 auto;
    min-width: 0;
    color: var(--text-muted);
    font-size: 0.78rem;
  }

  .history-queue {
    padding: 0.05rem 0.42rem;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.06);
    color: var(--text-muted);
    font-size: 0.7rem;
    text-transform: capitalize;
  }

  .history-time {
    margin-left: auto;
    color: var(--text-muted);
    font-size: 0.74rem;
    white-space: nowrap;
  }

  .history-paths {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.3rem 0.5rem;
    min-width: 0;
    padding: 0.3rem 0.45rem;
    background: var(--surface-inset);
    border-radius: var(--radius-sm);
    color: var(--text-muted);
    font-size: 0.76rem;
  }

  .history-paths .truncate {
    flex: 1 1 180px;
    min-width: 0;
  }

  .history-paths code {
    padding: 0;
    background: transparent;
    font-size: inherit;
  }

  .history-paths .arrow {
    color: var(--text-muted);
  }

  .preview-render-row {
    gap: 0.35rem;
    padding: 0.5rem 0.55rem;
    cursor: pointer;
  }

  .preview-render-row:hover {
    background: var(--panel-2);
  }

  .preview-render-row.active {
    border-color: rgba(105, 167, 255, 0.55);
    background: var(--accent-soft);
  }

  .preview-render-row .percent {
    margin-left: auto;
    font-variant-numeric: tabular-nums;
  }

  .pipeline-link {
    align-self: flex-start;
    display: inline-flex;
    align-items: center;
    min-height: 0;
    max-width: 100%;
    padding: 0.05rem 0.3rem;
    color: var(--accent);
    background: transparent;
    border-color: transparent;
    font-size: 0.78rem;
    text-align: left;
    overflow-wrap: anywhere;
  }

  .pipeline-link:hover:not(:disabled) {
    background: var(--panel-2);
    border-color: var(--border-soft);
  }

  .work-row .progress-track {
    height: 4px;
  }

  .work-row .error {
    margin: 0;
    padding: 0.35rem 0.5rem;
    font-size: 0.76rem;
  }

  @media (max-width: 640px) {
    .history-open {
      flex-basis: 100%;
    }
  }

  .jellyfin-delivery-chip {
    display: inline-flex;
    align-items: center;
    padding: 0.08rem 0.4rem;
    border: 1px solid var(--border-soft);
    border-radius: 999px;
    font-size: 0.68rem;
    font-weight: 600;
    letter-spacing: 0.02em;
    white-space: nowrap;
    color: var(--text-muted);
    background: rgba(255, 255, 255, 0.04);
  }

  .jellyfin-delivery-chip.delivered {
    color: #8fd6a8;
    border-color: rgba(105, 200, 140, 0.35);
  }

  .jellyfin-delivery-chip.uploading,
  .jellyfin-delivery-chip.pending {
    color: #f0cf8a;
    border-color: rgba(240, 207, 138, 0.35);
  }

  .jellyfin-delivery-chip.failed {
    color: #f09090;
    border-color: rgba(226, 100, 100, 0.45);
  }
</style>
