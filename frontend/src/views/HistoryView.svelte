<script lang="ts">
  import { api } from '../lib/api';
  import { formatDateTime, formatDuration, isTerminal, statusLabel } from '../lib/format';
  import { openCompare } from '../lib/stores';
  import type { AppState, Item } from '../lib/types';

  export let state: AppState;

  let filterStatus = 'all';
  let search = '';
  let expandedId: string | null = null;
  let error = '';
  let busyIds = new Set<string>();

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
      item.pipeline_snapshot.name.toLowerCase().includes(needle)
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
    if (!confirm(`Delete the record for "${item.label}"? Output files stay in the library.`)) return;
    error = '';
    return withBusy(item, () => api.deleteItem(item.id));
  }

  function compare(item: Item) {
    openCompare({
      left: item.source_relpath,
      right: item.output_relpath,
      leftLabel: 'Original',
      rightLabel: item.pipeline_snapshot.name,
    });
  }
</script>

<div class="page">
  <div class="page-head">
    <h2>History</h2>
    <p class="muted small">
      Finished full-run jobs. Deleting a record leaves output files untouched. Re-run copies the
      original pipeline snapshot into a new queued item.
    </p>
  </div>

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
  </div>
  {#if error}<p class="error">{error}</p>{/if}
  {#if filteredItems.length === 0}
    <div class="panel"><p class="muted">No finished items match.</p></div>
  {/if}

  <div class="history-list">
    {#each filteredItems as item (item.id)}
      <article class="panel history-card">
        <div class="history-head">
          <button
            type="button"
            class="expand-button"
            onclick={() => (expandedId = expandedId === item.id ? null : item.id)}
          >
            <span class="chevron">{expandedId === item.id ? '▾' : '▸'}</span>
            <strong>{item.label}</strong>
            <span class={`badge status-${item.status}`}>{statusLabel(item.status)}</span>
          </button>
          <div class="history-meta">
            <span>{item.pipeline_snapshot.name}</span>
            <span>{item.queue ?? '—'}</span>
            <span>{formatDateTime(item.finished_at ?? item.updated_at)}</span>
          </div>
        </div>
        <div class="history-paths">
          <span class="truncate"><code>{item.source_relpath}</code></span>
          <span class="arrow">→</span>
          <span class="truncate"><code>{item.output_relpath}</code></span>
        </div>
        {#if item.error}<p class="error small">{item.error}</p>{/if}
        <div class="card-actions">
          {#if item.status === 'completed'}
            <button type="button" class="secondary small" onclick={() => compare(item)}>
              Compare with original
            </button>
          {/if}
          {#if item.can_rerun}
            <button
              type="button"
              class="secondary small"
              disabled={busyIds.has(item.id)}
              onclick={() => rerun(item, 'normal')}>Re-run (normal)</button
            >
            <button
              type="button"
              class="secondary small"
              disabled={busyIds.has(item.id)}
              onclick={() => rerun(item, 'priority')}>Re-run (priority)</button
            >
          {/if}
          {#if item.can_delete}
            <button type="button" class="danger small" disabled={busyIds.has(item.id)} onclick={() => remove(item)}>
              Delete record
            </button>
          {/if}
        </div>

        {#if expandedId === item.id}
          <div class="history-details">
            <div class="detail-grid">
              <div><span class="detail-label">Created</span>{formatDateTime(item.created_at)}</div>
              <div><span class="detail-label">Started</span>{formatDateTime(item.started_at)}</div>
              <div><span class="detail-label">Finished</span>{formatDateTime(item.finished_at)}</div>
              <div><span class="detail-label">Output</span><code>{item.output_relpath}</code></div>
            </div>
            {#if item.source_url}
              <p class="muted small">Source URL: <code>{item.source_url}</code></p>
            {/if}
            <h4>Stages</h4>
            <div class="stage-history">
              {#each item.stages as stage}
                <div class="stage-history-row">
                  <span class={`badge status-${stage.status}`}>{statusLabel(stage.status)}</span>
                  <strong>{stage.index + 1}. {stage.worker}</strong>
                  <span>{Math.round(stage.percent)}%</span>
                  {#if stage.eta_seconds !== null}<span>ETA {formatDuration(stage.eta_seconds)}</span>{/if}
                  {#if stage.window_restricted}<span class="chip">window restricted</span>{/if}
                  {#if stage.started_at}<span class="muted small">start {formatDateTime(stage.started_at)}</span>{/if}
                  {#if stage.finished_at}<span class="muted small">end {formatDateTime(stage.finished_at)}</span>{/if}
                  {#if stage.worker_job_id}<span class="muted small">worker job {stage.worker_job_id}</span>{/if}
                  {#if stage.error}<span class="error small">{stage.error}</span>{/if}
                </div>
              {/each}
            </div>
            <h4>Pipeline snapshot</h4>
            <pre class="snapshot-json">{JSON.stringify(item.pipeline_snapshot, null, 2)}</pre>
          </div>
        {/if}
      </article>
    {/each}
  </div>
</div>
