<script lang="ts">
  import { api } from '../lib/api';
  import WorkRow from '../lib/components/WorkRow.svelte';
  import { basename, isTerminal, pipelineLabel } from '../lib/format';
  import { navigate } from '../lib/router';
  import { openCompare } from '../lib/stores';
  import type { ActionMenuItem, AppState, Item } from '../lib/types';

  export let state: AppState;

  let filterStatus = 'all';
  let search = '';
  let error = '';
  let busyIds = new Set<string>();

  $: filtersActive = filterStatus !== 'all' || search.trim() !== '';

  function clearFilters() {
    filterStatus = 'all';
    search = '';
  }

  $: terminalItems = state.items
    .filter((item) => item.kind === 'full' && isTerminal(item.status))
    .sort((a, b) => {
      const left = a.finished_at ?? a.updated_at;
      const right = b.finished_at ?? b.updated_at;
      return right.localeCompare(left);
    });
  $: filteredItems = terminalItems.filter((item) => {
    if (filterStatus !== 'all' && item.status !== filterStatus) return false;
    if (!search.trim()) return true;
    const needle = search.trim().toLowerCase();
    return (
      item.label.toLowerCase().includes(needle) ||
      item.source_relpath.toLowerCase().includes(needle) ||
      item.output_relpath.toLowerCase().includes(needle) ||
      pipelineLabel(item.pipeline_snapshot).toLowerCase().includes(needle) || item.pipeline_snapshot.technical_name?.toLowerCase().includes(needle)
    );
  });

  async function withBusy(item: Item, task: () => Promise<unknown>) {
    if (busyIds.has(item.id)) return;
    busyIds = new Set([...busyIds, item.id]);
    try {
      await task();
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      const next = new Set(busyIds);
      next.delete(item.id);
      busyIds = next;
    }
  }

  function rerun(item: Item, queue: 'normal' | 'priority') {
    error = '';
    return withBusy(item, () => api.rerunItem(item.id, queue));
  }

  function remove(item: Item) {
    if (!confirm(`Delete job "${item.label}"? Its output files stay in the library.`)) return;
    error = '';
    return withBusy(item, () => api.deleteItem(item.id));
  }

  function retryDelivery(item: Item) {
    error = '';
    return withBusy(item, () => api.retryJellyfinDelivery(item.id));
  }

  function compare(item: Item) {
    if (!item.can_rerun) return;
    openCompare({
      left: item.source_relpath,
      right: item.output_relpath,
      leftLabel: `Source (${basename(item.source_relpath)})`,
      rightLabel: pipelineLabel(item.pipeline_snapshot),
    });
  }

  function historyMenu(item: Item): ActionMenuItem[] {
    const items: ActionMenuItem[] = [];
    if (item.status === 'completed' && item.can_rerun) {
      items.push({ label: 'Compare', onSelect: () => compare(item) });
    }
    if (item.can_rerun) {
      items.push({
        label: 'Re-run · Normal queue',
        disabled: busyIds.has(item.id),
        onSelect: () => {
          void rerun(item, 'normal');
        },
      });
      items.push({
        label: 'Re-run · Priority queue',
        disabled: busyIds.has(item.id),
        onSelect: () => {
          void rerun(item, 'priority');
        },
      });
    }
    if (item.can_retry_jellyfin) {
      items.push({
        label: 'Retry Jellyfin delivery',
        disabled: busyIds.has(item.id),
        onSelect: () => {
          void retryDelivery(item);
        },
      });
    }
    if (item.can_delete) {
      items.push({
        label: 'Delete job',
        danger: true,
        disabled: busyIds.has(item.id),
        onSelect: () => {
          void remove(item);
        },
      });
    }
    return items;
  }
</script>

<div class="jobs-tab-content">
  <section class="work-history">
    <div class="section-head">
      <h3>History</h3>
      <span class="muted small">
        {terminalItems.length === 0
          ? 'Completed, failed, and cancelled full-run jobs appear here.'
          : `${terminalItems.length} finished job${terminalItems.length === 1 ? '' : 's'}`}
      </span>
    </div>

    {#if terminalItems.length > 0}
      <div class="filters-row">
        <label class="inline-field">
          Status
          <select bind:value={filterStatus}>
            <option value="all">All</option>
            <option value="completed">Completed</option>
            <option value="failed">Failed</option>
            <option value="cancelled">Cancelled</option>
          </select>
        </label>
        <label class="inline-field grow">
          Search
          <input type="search" placeholder="source, output, pipeline…" bind:value={search} />
        </label>
        {#if filtersActive}
          <button type="button" class="secondary small" onclick={clearFilters}>Clear</button>
        {/if}
        <span class="filter-count muted small">{filteredItems.length} of {terminalItems.length}</span>
      </div>
    {/if}
    {#if error}<p class="error">{error}</p>{/if}
    {#if filteredItems.length === 0}
      <div class="empty-state">
        {#if filtersActive}
          <strong>No matching history</strong>
          <p>No finished jobs match the current filters and search.</p>
          <button type="button" class="secondary small" onclick={clearFilters}>Clear filters</button>
        {:else}
          <strong>No finished jobs yet</strong>
          <p>Full-run jobs appear here once they complete, fail or are cancelled.</p>
          <button
            type="button"
            class="primary small"
            onclick={() => navigate({ view: 'work', newJob: true, jobSource: null })}
          >
            New job
          </button>
        {/if}
      </div>
    {:else}
      <div class="history-list">
        {#each filteredItems as item (item.id)}
          <WorkRow
            {item}
            variant="history"
            busy={busyIds.has(item.id)}
            menuItems={historyMenu(item)}
            onOpen={() => navigate({ itemId: item.id })}
          />
        {/each}
      </div>
    {/if}
  </section>
</div>

<style>
  .jobs-tab-content {
    display: flex;
    flex-direction: column;
    gap: 1rem;
  }

  .work-history {
    display: flex;
    flex-direction: column;
    gap: 0.75rem;
    min-width: 0;
  }

  .filter-count {
    margin-left: auto;
    white-space: nowrap;
  }

  @media (max-width: 640px) {
    .filter-count {
      margin-left: 0;
    }
  }
</style>
