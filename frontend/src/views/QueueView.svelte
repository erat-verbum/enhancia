<script lang="ts">
  import { api } from '../lib/api';
  import WorkRow from '../lib/components/WorkRow.svelte';
  import { basename, formatClock, isTerminal, statusLabel } from '../lib/format';
  import { navigate } from '../lib/router';
  import type {
    ActionMenuItem,
    AppState,
    Item,
    PreviewSession,
  } from '../lib/types';

  export let state: AppState;

  let drag: { id: string; queue: string } | null = null;
  let dragOverLane: string | null = null;
  let error = '';
  let pendingOrders: Record<'normal' | 'priority', string[] | null> = {
    normal: null,
    priority: null,
  };
  let reorderChain: Promise<void> = Promise.resolve();

  $: fullItems = state.items.filter((item) => item.kind === 'full' && !isTerminal(item.status));
  $: priorityBase = fullItems
    .filter((item) => item.queue === 'priority')
    .sort((a, b) => a.position - b.position);
  $: normalBase = fullItems
    .filter((item) => item.queue === 'normal')
    .sort((a, b) => a.position - b.position);
  $: priorityItems = applyPendingOrder(priorityBase, pendingOrders.priority);
  $: normalItems = applyPendingOrder(normalBase, pendingOrders.normal);
  $: syncPendingOrder('priority', priorityBase);
  $: syncPendingOrder('normal', normalBase);
  $: previewSessionRows = state.preview_sessions
    .map((session) => {
      const items = session.candidates
        .map((candidate) => state.items.find((item) => item.id === candidate.item_id))
        .filter((item): item is Item => Boolean(item));
      const clipActive = ['download_pending', 'downloading', 'pending', 'preparing'].includes(
        session.clip_status,
      );
      return {
        session,
        items,
        active: clipActive || items.some((item) => !isTerminal(item.status)),
      };
    })
    .filter((row) => row.active);

  function isMovable(item: Item): boolean {
    return item.status === 'queued' || item.status === 'waiting_schedule';
  }

  function queuedIds(items: Item[]): string[] {
    return items.filter(isMovable).map((item) => item.id);
  }

  function applyPendingOrder(items: Item[], order: string[] | null): Item[] {
    if (!order) return items;
    const byId = new Map(items.map((item) => [item.id, item]));
    const pendingIds = new Set(order);
    let nextIndex = 0;
    return items.map((item) => {
      if (!isMovable(item) || !pendingIds.has(item.id)) return item;
      const nextId = order[nextIndex++];
      return byId.get(nextId) ?? item;
    });
  }

  function syncPendingOrder(lane: 'normal' | 'priority', base: Item[]) {
    const pending = pendingOrders[lane];
    if (!pending) return;
    const current = queuedIds(base);
    const sameSet =
      pending.length === current.length && pending.every((id) => current.includes(id));
    if (!sameSet || pending.every((id, index) => id === current[index])) {
      pendingOrders[lane] = null;
    }
  }

  function sendReorder(lane: 'normal' | 'priority', nextIds: string[]) {
    pendingOrders = { ...pendingOrders, [lane]: nextIds };
    reorderChain = reorderChain.then(async () => {
      try {
        await api.reorderQueue(lane, nextIds);
      } catch (exc) {
        error = exc instanceof Error ? exc.message : String(exc);
        pendingOrders = { ...pendingOrders, [lane]: null };
      }
    });
    return reorderChain;
  }

  function laneItems(item: Item): Item[] {
    return item.queue === 'priority' ? priorityItems : normalItems;
  }

  function canMoveUp(item: Item): boolean {
    if (!isMovable(item)) return false;
    return queuedIds(laneItems(item)).indexOf(item.id) > 0;
  }

  function canMoveDown(item: Item): boolean {
    if (!isMovable(item)) return false;
    const ids = queuedIds(laneItems(item));
    return ids.indexOf(item.id) >= 0 && ids.indexOf(item.id) < ids.length - 1;
  }

  async function reorderQueued(item: Item, delta: number) {
    if (!item.queue) return;
    const ids = queuedIds(laneItems(item));
    const index = ids.indexOf(item.id);
    const target = index + delta;
    if (index < 0 || target < 0 || target >= ids.length) return;
    const next = [...ids];
    [next[index], next[target]] = [next[target], next[index]];
    error = '';
    await sendReorder(item.queue, next);
  }

  async function moveToTail(item: Item, lane: 'normal' | 'priority') {
    error = '';
    if (item.queue !== lane) {
      clearPending();
      try {
        await api.moveItem(item.id, lane);
      } catch (exc) {
        error = exc instanceof Error ? exc.message : String(exc);
      }
      return;
    }
    const ids = queuedIds(lane === 'priority' ? priorityItems : normalItems);
    if (!ids.includes(item.id)) return;
    await sendReorder(lane, [...ids.filter((id) => id !== item.id), item.id]);
  }

  function clearPending() {
    pendingOrders = { normal: null, priority: null };
  }

  function onDragStart(event: DragEvent, item: Item) {
    if (item.kind !== 'full' || !isMovable(item) || !item.queue) {
      event.preventDefault();
      return;
    }
    drag = { id: item.id, queue: item.queue };
    event.dataTransfer?.setData('text/plain', item.id);
    if (event.dataTransfer) event.dataTransfer.effectAllowed = 'move';
  }

  function onDragEnd() {
    drag = null;
    dragOverLane = null;
  }

  function onDragOverLane(event: DragEvent, lane: string) {
    if (!drag) return;
    event.preventDefault();
    dragOverLane = lane;
    if (event.dataTransfer) event.dataTransfer.dropEffect = drag.queue === lane ? 'move' : 'copy';
  }

  async function onLaneDrop(event: DragEvent, lane: 'normal' | 'priority') {
    event.preventDefault();
    const current = drag;
    drag = null;
    dragOverLane = null;
    if (!current) return;
    if (current.queue === lane) {
      const dragged = (lane === 'priority' ? priorityItems : normalItems).find(
        (item) => item.id === current.id,
      );
      if (dragged) await moveToTail(dragged, lane);
    } else {
      clearPending();
      try {
        await api.moveItem(current.id, lane);
      } catch (exc) {
        error = exc instanceof Error ? exc.message : String(exc);
      }
    }
  }

  async function onItemDrop(event: DragEvent, target: Item, after: boolean) {
    event.preventDefault();
    event.stopPropagation();
    const current = drag;
    drag = null;
    dragOverLane = null;
    if (!current || !target.queue) return;
    if (current.queue !== target.queue) {
      clearPending();
      try {
        await api.moveItem(current.id, target.queue);
      } catch (exc) {
        error = exc instanceof Error ? exc.message : String(exc);
      }
      return;
    }
    if (!isMovable(target)) return;
    if (current.id === target.id) return;
    const lane = target.queue;
    const ids = queuedIds(lane === 'priority' ? priorityItems : normalItems);
    if (!ids.includes(current.id) || !ids.includes(target.id)) return;
    const without = ids.filter((id) => id !== current.id);
    const targetIndex = without.indexOf(target.id);
    const insertAt = targetIndex + (after ? 1 : 0);
    const nextIds = [...without.slice(0, insertAt), current.id, ...without.slice(insertAt)];
    await sendReorder(lane, nextIds);
  }

  async function action(item: Item, name: 'pause' | 'resume' | 'cancel') {
    error = '';
    try {
      await api.itemAction(item.id, name);
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    }
  }

  async function move(item: Item, lane: 'normal' | 'priority') {
    error = '';
    clearPending();
    try {
      await api.moveItem(item.id, lane);
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    }
  }

  function menuItemsFor(item: Item): ActionMenuItem[] {
    const items: ActionMenuItem[] = [
      {
        label: item.can_edit ? 'Edit' : 'Details',
        onSelect: () => navigate({ itemId: item.id }),
      },
    ];
    if (isMovable(item)) {
      items.push({
        label: 'Move up',
        disabled: !canMoveUp(item),
        onSelect: () => {
          void reorderQueued(item, -1);
        },
      });
      items.push({
        label: 'Move down',
        disabled: !canMoveDown(item),
        onSelect: () => {
          void reorderQueued(item, 1);
        },
      });
      if (item.queue === 'normal') {
        items.push({
          label: 'Move to priority',
          onSelect: () => {
            void move(item, 'priority');
          },
        });
      } else if (item.queue === 'priority') {
        items.push({
          label: 'Move to normal',
          onSelect: () => {
            void move(item, 'normal');
          },
        });
      }
    }
    if (item.can_cancel) {
      items.push({
        label: 'Cancel',
        danger: true,
        onSelect: () => {
          void action(item, 'cancel');
        },
      });
    }
    return items;
  }

  function clampPercent(value: number): number {
    return Math.max(0, Math.min(100, value));
  }

  function clipBadgeClass(status: PreviewSession['clip_status']): string {
    if (status === 'ready') return 'status-completed';
    if (status === 'failed') return 'status-failed';
    if (status === 'downloading' || status === 'preparing') return 'status-running';
    return 'status-queued';
  }

  function clipStatusText(session: PreviewSession): string {
    if (session.clip_status === 'downloading') {
      return `downloading ${Math.round(session.download_progress)}%`;
    }
    if (session.clip_status === 'download_pending') return 'download queued';
    if (session.clip_status === 'ready' || session.clip_status === 'failed') {
      return session.clip_status;
    }
    return `${statusLabel(session.clip_status)}…`;
  }

  function sessionProgressText(row: { session: PreviewSession; items: Item[] }): string {
    const total = row.session.candidates.length;
    const done = row.items.filter((item) => item.status === 'completed').length;
    return `${done}/${total} rendered`;
  }

  function sessionPercent(row: { session: PreviewSession; items: Item[] }): number {
    if (
      row.session.clip_status === 'downloading' ||
      row.session.clip_status === 'download_pending'
    ) {
      return clampPercent(row.session.download_progress);
    }
    if (row.items.length === 0) return 0;
    const average =
      row.items.reduce((sum, item) => sum + clampPercent(item.percent), 0) / row.items.length;
    return clampPercent(average);
  }
</script>

<div class="jobs-tab-content">
  {#if error}<p class="error">{error}</p>{/if}

  <div class="queue-layout">
    <section
      class="panel lane priority-lane"
      class:empty-lane={priorityItems.length === 0}
      class:drag-over={dragOverLane === 'priority'}
      role="region"
      aria-label="Priority lane"
      ondragover={(event) => onDragOverLane(event, 'priority')}
      ondragleave={() => (dragOverLane = null)}
      ondrop={(event) => onLaneDrop(event, 'priority')}
    >
      <div class="lane-head">
        <h3><span class="lane-dot priority-dot"></span>Priority</h3>
        <span class="count" aria-label={`${priorityItems.length} items`}>{priorityItems.length}</span>
      </div>
      {#if priorityItems.length > 0}
        <p class="lane-subtitle">Runs before normal work when a slot frees up.</p>
      {/if}
      {#if priorityItems.length === 0}
        <p class="lane-empty">Nothing queued. Promote a job or drag one here.</p>
      {/if}
      {#each priorityItems as item (item.id)}
        <WorkRow
          {item}
          variant="queue"
          menuItems={menuItemsFor(item)}
          onOpen={() => navigate({ itemId: item.id })}
          onAction={(name) => {
            void action(item, name);
          }}
          onDragStart={(event) => onDragStart(event, item)}
          onDragEnd={onDragEnd}
          onDragOver={(event) => {
            if (drag) event.preventDefault();
          }}
          onDrop={(event, after) => {
            void onItemDrop(event, item, after);
          }}
        />
      {/each}
      {#if drag}
        <div
          class="lane-tail-drop"
          role="presentation"
          ondragover={(event) => event.preventDefault()}
          ondrop={(event) => onLaneDrop(event, 'priority')}
        >Drop here to move to the end</div>
      {/if}
    </section>

    <section
      class="panel lane normal-lane"
      class:empty-lane={normalItems.length === 0}
      class:drag-over={dragOverLane === 'normal'}
      role="region"
      aria-label="Normal lane"
      ondragover={(event) => onDragOverLane(event, 'normal')}
      ondragleave={() => (dragOverLane = null)}
      ondrop={(event) => onLaneDrop(event, 'normal')}
    >
      <div class="lane-head">
        <h3><span class="lane-dot normal-dot"></span>Normal</h3>
        <span class="count" aria-label={`${normalItems.length} items`}>{normalItems.length}</span>
      </div>
      {#if normalItems.length > 0}
        <p class="lane-subtitle">Runs in order, respecting time windows.</p>
      {/if}
      {#if normalItems.length === 0}
        <p class="lane-empty">Nothing queued. New full runs wait here in order.</p>
      {/if}
      {#each normalItems as item (item.id)}
        <WorkRow
          {item}
          variant="queue"
          menuItems={menuItemsFor(item)}
          onOpen={() => navigate({ itemId: item.id })}
          onAction={(name) => {
            void action(item, name);
          }}
          onDragStart={(event) => onDragStart(event, item)}
          onDragEnd={onDragEnd}
          onDragOver={(event) => {
            if (drag) event.preventDefault();
          }}
          onDrop={(event, after) => {
            void onItemDrop(event, item, after);
          }}
        />
      {/each}
      {#if drag}
        <div
          class="lane-tail-drop"
          role="presentation"
          ondragover={(event) => event.preventDefault()}
          ondrop={(event) => onLaneDrop(event, 'normal')}
        >Drop here to move to the end</div>
      {/if}
    </section>

    <section class="panel lane preview-lane" class:empty-lane={previewSessionRows.length === 0}>
      <div class="lane-head">
        <h3><span class="lane-dot preview-dot"></span>Preview renders</h3>
        <span class="count" aria-label={`${previewSessionRows.length} active sessions`}>
          {previewSessionRows.length}
        </span>
      </div>
      {#if previewSessionRows.length > 0}
        <p class="lane-subtitle">FIFO. Bypasses time windows and preempts full-run jobs.</p>
      {/if}
      {#if previewSessionRows.length === 0}
        <p class="lane-empty">No preview renders active.</p>
      {/if}
      {#each previewSessionRows as row (row.session.id)}
        <button
          type="button"
          class="preview-session-card"
          data-session-id={row.session.id}
          onclick={() =>
            navigate({
              view: 'media',
              mediaTab: 'review',
              previewSession: row.session.id,
              compare: null,
              itemId: null,
            })}
        >
          <span class="session-card-head">
            <strong class="session-title truncate">{basename(row.session.source_relpath)}</strong>
            <span class={`badge ${clipBadgeClass(row.session.clip_status)}`}>
              {clipStatusText(row.session)}
            </span>
          </span>
          <span class="session-card-progress">
            <span class="muted small">{sessionProgressText(row)}</span>
            <span class="session-percent">{Math.round(sessionPercent(row))}%</span>
          </span>
          <span class="progress-track">
            <span
              class="progress-fill"
              style={`width: ${sessionPercent(row)}%`}
            ></span>
          </span>
          <span class="session-card-meta">
            clip @ {formatClock(row.session.timestamp)} · {row.session.duration}s · {row.session.candidates.length} candidate{row.session.candidates.length === 1 ? '' : 's'}
          </span>
        </button>
      {/each}
    </section>
  </div>
</div>

<style>
  .jobs-tab-content {
    display: flex;
    flex-direction: column;
    gap: 1rem;
  }

  .lane.empty-lane {
    min-height: 0;
    padding: 0.7rem 0.85rem;
    gap: 0.35rem;
  }

  .lane.empty-lane .lane-empty {
    padding: 0;
    font-size: 0.77rem;
  }

  .lane-head h3 {
    display: inline-flex;
    align-items: center;
    gap: 0.45rem;
  }

  .lane-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    flex-shrink: 0;
  }

  .priority-dot {
    background: var(--warning);
  }

  .normal-dot {
    background: var(--accent);
  }

  .preview-dot {
    background: #a78bfa;
  }

  .lane-subtitle {
    margin: -0.35rem 0 0.15rem;
    color: var(--text-muted);
    font-size: 0.78rem;
    line-height: 1.4;
  }

  .lane-empty {
    margin: 0;
    padding: 0.55rem 0.1rem;
    color: var(--text-muted);
    font-size: 0.8rem;
    line-height: 1.45;
  }

  .preview-session-card {
    display: flex;
    flex-direction: column;
    align-items: stretch;
    justify-content: flex-start;
    gap: 0.35rem;
    width: 100%;
    min-height: 0;
    padding: 0.55rem 0.65rem;
    text-align: left;
    color: var(--text);
    background: #11161d;
    border: 1px solid var(--border-soft);
    border-radius: var(--radius-sm);
  }

  .preview-session-card:hover:not(:disabled) {
    background: #141b24;
    border-color: rgba(167, 139, 250, 0.5);
  }

  .session-card-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
    width: 100%;
    min-width: 0;
  }

  .session-title {
    min-width: 0;
    font-size: 0.86rem;
    font-weight: 600;
  }

  .session-card-progress {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 0.5rem;
    width: 100%;
    min-width: 0;
  }

  .session-percent {
    color: var(--text-muted);
    font-size: 0.74rem;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }

  .preview-session-card .progress-track,
  .preview-session-card .progress-fill {
    display: block;
  }

  .session-card-meta {
    color: var(--text-muted);
    font-size: 0.74rem;
    line-height: 1.35;
  }
</style>
