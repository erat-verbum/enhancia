<script lang="ts">
  import { formatDuration, statusLabel } from '../format';
  import type { Item } from '../types';

  export let item: Item;
  export let isNormal = false;
  export let showQueue = true;
  export let onAction: (name: 'pause' | 'resume' | 'cancel') => void;
  export let onEdit: () => void = () => {};
  export let onMove: (lane: 'normal' | 'priority') => void = () => {};
  export let onDragStart: (event: DragEvent) => void = () => {};
  export let onDragEnd: () => void = () => {};
  export let onDragOver: (event: DragEvent) => void = () => {};
  export let onDrop: (event: DragEvent, after: boolean) => void = () => {};
  export let canMoveUp = false;
  export let canMoveDown = false;
  export let onReorder: (delta: number) => void = () => {};

  $: movable = item.kind === 'full' && (item.status === 'queued' || item.status === 'waiting_schedule');
  $: draggable = movable;
</script>

<article
  data-item-id={item.id}
  class="queue-card"
  class:draggable
  class:active-card={item.status === 'running'}
  draggable={draggable}
  ondragstart={(event) => onDragStart(event)}
  ondragend={onDragEnd}
  ondragover={(event) => onDragOver(event)}
  ondrop={(event) => {
    const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
    onDrop(event, event.clientY > rect.top + rect.height / 2);
  }}
>
  <div class="card-head">
    <div class="card-title">
      {#if draggable}<span class="drag-handle" title="Drag to reorder">⋮⋮</span>{/if}
      <strong>{item.label}</strong>
      <span class={`badge status-${item.status}`}>{statusLabel(item.status)}</span>
      {#if item.wait_reason}<span class="wait-reason">{item.wait_reason}</span>{/if}
    </div>
    {#if showQueue && item.queue}
      <span class="queue-chip">{isNormal ? 'normal' : 'priority'}</span>
    {/if}
  </div>
  <div class="card-meta">
    {#if item.kind === 'full'}
      <span>{item.pipeline_snapshot.name}</span>
    {:else}
      <span>{item.pipeline_snapshot.stages.map((stage) => stage.worker).join(' → ')}</span>
    {/if}
    <span>Stage {Math.min(item.stage_index + 1, item.stages.length)} of {item.stages.length}</span>
    {#if item.status === 'downloading' && item.download_progress > 0}
      <span>Download {Math.round(item.download_progress)}%</span>
    {/if}
    {#if item.eta_seconds !== null}<span>ETA {formatDuration(item.eta_seconds)}</span>{/if}
  </div>
  <div class="progress-track">
    <div
      class="progress-fill"
      class:paused-fill={item.status === 'paused' || item.status === 'waiting_schedule'}
      style={`width: ${Math.max(0, Math.min(100, item.percent))}%`}
    ></div>
  </div>
  {#if item.kind === 'full'}
    <div class="card-meta small">
      <span class="truncate" title={item.source_relpath}>in: {item.source_relpath}</span>
      <span class="truncate" title={item.output_relpath}>out: {item.output_relpath}</span>
    </div>
  {/if}
  {#if item.error}<p class="error small">{item.error}</p>{/if}
  <div class="card-actions">
    {#if item.can_edit}
      <button type="button" class="secondary small" onclick={onEdit}>Edit</button>
    {/if}
    {#if item.can_pause}
      <button type="button" class="secondary small" onclick={() => onAction('pause')}>Pause</button>
    {/if}
    {#if item.can_resume}
      <button type="button" class="secondary small" onclick={() => onAction('resume')}>Resume</button>
    {/if}
    {#if movable}
      <button type="button" class="secondary small" disabled={!canMoveUp} title="Move up in queue" onclick={() => onReorder(-1)}>↑ Up</button>
      <button type="button" class="secondary small" disabled={!canMoveDown} title="Move down in queue" onclick={() => onReorder(1)}>↓ Down</button>
      {#if isNormal}
        <button type="button" class="secondary small" onclick={() => onMove('priority')}>↑ Priority</button>
      {:else}
        <button type="button" class="secondary small" onclick={() => onMove('normal')}>↓ Normal</button>
      {/if}
    {/if}
    {#if item.can_cancel}
      <button type="button" class="danger small" onclick={() => onAction('cancel')}>Cancel</button>
    {/if}
  </div>
</article>
