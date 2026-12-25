<script lang="ts">
  import { api } from '../lib/api';
  import ItemEditor from '../lib/components/ItemEditor.svelte';
  import QueueItemCard from '../lib/components/QueueItemCard.svelte';
  import { isTerminal } from '../lib/format';
  import type { AppState, Item } from '../lib/types';

  export let state: AppState;

  let drag: { id: string; queue: string } | null = null;
  let dragOverLane: string | null = null;
  let editingId: string | null = null;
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
  $: previewItems = state.items
    .filter((item) => item.kind === 'preview' && !isTerminal(item.status))
    .sort((a, b) => a.position - b.position);
  $: editing = editingId ? (fullItems.find((item) => item.id === editingId) ?? null) : null;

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
</script>

<div class="page">
  <div class="page-head">
    <h2>Queue</h2>
    <p class="muted small">
      Drag queued items within a lane to reorder, or drop on the other lane to promote/demote.
      Preview renders take the top lane and preempt full-run work at the next safe checkpoint.
    </p>
  </div>
  {#if error}<p class="error">{error}</p>{/if}

  <div class="queue-layout">
    <section
      class="panel lane priority-lane"
      class:drag-over={dragOverLane === 'priority'}
      role="region"
      aria-label="Priority lane"
      ondragover={(event) => onDragOverLane(event, 'priority')}
      ondragleave={() => (dragOverLane = null)}
      ondrop={(event) => onLaneDrop(event, 'priority')}
    >
      <div class="lane-head">
        <h3>Priority</h3>
        <span class="count">{priorityItems.length}</span>
      </div>
      {#if priorityItems.length === 0}
        <p class="muted small empty-lane">No priority work waiting.</p>
      {/if}
      {#each priorityItems as item (item.id)}
        <QueueItemCard
          {item}
          isNormal={false}
          onAction={(name) => action(item, name)}
          onEdit={() => (editingId = item.id)}
          onMove={(lane) => move(item, lane)}
          onDragStart={(event) => onDragStart(event, item)}
          onDragEnd={onDragEnd}
          onDragOver={(event) => drag && event.preventDefault()}
          onDrop={(event, after) => onItemDrop(event, item, after)}
          canMoveUp={canMoveUp(item)}
          canMoveDown={canMoveDown(item)}
          onReorder={(delta) => reorderQueued(item, delta)}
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
      class:drag-over={dragOverLane === 'normal'}
      role="region"
      aria-label="Normal lane"
      ondragover={(event) => onDragOverLane(event, 'normal')}
      ondragleave={() => (dragOverLane = null)}
      ondrop={(event) => onLaneDrop(event, 'normal')}
    >
      <div class="lane-head">
        <h3>Normal</h3>
        <span class="count">{normalItems.length}</span>
      </div>
      {#if normalItems.length === 0}
        <p class="muted small empty-lane">No normal work waiting.</p>
      {/if}
      {#each normalItems as item (item.id)}
        <QueueItemCard
          {item}
          isNormal={true}
          onAction={(name) => action(item, name)}
          onEdit={() => (editingId = item.id)}
          onMove={(lane) => move(item, lane)}
          onDragStart={(event) => onDragStart(event, item)}
          onDragEnd={onDragEnd}
          onDragOver={(event) => drag && event.preventDefault()}
          onDrop={(event, after) => onItemDrop(event, item, after)}
          canMoveUp={canMoveUp(item)}
          canMoveDown={canMoveDown(item)}
          onReorder={(delta) => reorderQueued(item, delta)}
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

    <section class="panel lane preview-lane">
      <div class="lane-head">
        <h3>Preview renders</h3>
        <span class="count">{previewItems.length}</span>
      </div>
      <p class="muted small">FIFO. Bypass time windows and preempt full-run jobs.</p>
      {#if previewItems.length === 0}
        <p class="muted small empty-lane">No preview renders queued.</p>
      {/if}
      {#each previewItems as item (item.id)}
        <QueueItemCard
          {item}
          showQueue={false}
          onAction={(name) => action(item, name)}
        />
      {/each}
    </section>
  </div>

  {#if editing && editing.can_edit}
    <ItemEditor
      item={editing}
      {state}
      onClose={() => (editingId = null)}
      onSaved={() => (editingId = null)}
    />
  {/if}
</div>
