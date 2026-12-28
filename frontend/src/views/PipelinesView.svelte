<script lang="ts">
  import { get } from 'svelte/store';
  import { api } from '../lib/api';
  import { pipelineLabel } from '../lib/format';
  import StagesEditor from '../lib/components/StagesEditor.svelte';
  import { navigate, route } from '../lib/router';
  import type { AppState, StageSpec } from '../lib/types';

  export let state: AppState;

  let selectedId: string | null = null;
  let creating = false;
  let technicalName = '';
  let displayName = '';
  let stages: StageSpec[] = [];
  let error = '';
  let message = '';
  let saving = false;
  let deletedIds = new Set<string>();
  let revision = 0;
  let draftToken = 0;
  let loadedKey = '';
  let pendingCreatedId: string | null = null;
  let baseline = JSON.stringify({ technicalName: '', displayName: '', stages: [] });

  $: workers = state.workers;
  $: workerSchemas = workers.map((worker) => worker.schema);
  $: livePipelines = state.pipelines.filter((pipeline) => !deletedIds.has(pipeline.id));
  $: liveIds = livePipelines.map((pipeline) => pipeline.id).join('|');
  $: routeView = $route.view;
  $: routeSetupTab = $route.setupTab;
  $: routeId =
    routeView === 'setup' && routeSetupTab === 'pipelines' ? $route.pipelineId : null;
  $: routeNew =
    routeView === 'setup' && routeSetupTab === 'pipelines' && $route.pipelineNew;
  $: currentSnapshot = JSON.stringify({ technicalName, displayName, stages });
  $: dirty = currentSnapshot !== baseline;
  $: syncRouteSelection(routeView, routeSetupTab, routeId, routeNew, liveIds);

  function syncRouteSelection(
    view: string,
    setupTab: string,
    requestedId: string | null,
    requestedNew: boolean,
    joinedIds: string,
  ) {
    if (view !== 'setup' || setupTab !== 'pipelines') return;
    if (requestedNew) {
      if (loadedKey !== 'new') {
        loadedKey = 'new';
        draftToken += 1;
        revision += 1;
        creating = true;
        selectedId = null;
        technicalName = '';
        displayName = '';
        stages = [];
        baseline = JSON.stringify({ technicalName, displayName, stages });
        error = '';
        message = '';
      }
      return;
    }
    const ids = joinedIds ? joinedIds.split('|') : [];
    if (pendingCreatedId && requestedId === pendingCreatedId && !ids.includes(requestedId)) {
      return;
    }
    if (pendingCreatedId && ids.includes(pendingCreatedId)) {
      pendingCreatedId = null;
    }
    const targetId = requestedId && ids.includes(requestedId) ? requestedId : ids[0] ?? null;
    if (!targetId) {
      if (loadedKey !== '') {
        loadedKey = '';
        draftToken += 1;
        revision += 1;
        creating = false;
        selectedId = null;
        technicalName = '';
        displayName = '';
        stages = [];
        baseline = JSON.stringify({ technicalName, displayName, stages });
      }
      return;
    }
    if (loadedKey === targetId) return;
    loadedKey = targetId;
    loadPipelineState(targetId);
    if (
      $route.view === 'setup' &&
      $route.setupTab === 'pipelines' &&
      ($route.pipelineId !== targetId || $route.pipelineNew)
    ) {
      queueMicrotask(() => {
        const current = get(route);
        if (current.view !== 'setup' || current.setupTab !== 'pipelines') return;
        if (current.pipelineId !== targetId || current.pipelineNew) {
          navigate(
            {
              view: 'setup',
              setupTab: 'pipelines',
              pipelineId: targetId,
              pipelineNew: false,
            },
            { replace: true },
          );
        }
      });
    }
  }

  function loadPipelineState(id: string) {
    const pipeline = state.pipelines.find((entry) => entry.id === id);
    if (!pipeline) return;
    draftToken += 1;
    revision += 1;
    selectedId = id;
    creating = false;
    technicalName = pipeline.technical_name;
    displayName = pipeline.display_name ?? '';
    stages = JSON.parse(JSON.stringify(pipeline.stages)) as StageSpec[];
    baseline = JSON.stringify({ technicalName, displayName, stages });
    error = '';
    message = '';
  }

  function selectPipeline(id: string) {
    if (!creating && selectedId === id) return;
    navigate({ view: 'setup', setupTab: 'pipelines', pipelineId: id, pipelineNew: false });
  }

  function startNew() {
    navigate({ view: 'setup', setupTab: 'pipelines', pipelineId: null, pipelineNew: true });
  }

  async function save() {
    const requestDraft = draftToken;
    const wasCreating = creating;
    const targetId = selectedId;
    const saveTechnicalName = technicalName;
    const saveDisplayName = displayName.trim() || null;
    const saveStages = JSON.parse(JSON.stringify(stages)) as StageSpec[];
    saving = true;
    error = '';
    message = '';
    try {
      if (wasCreating) {
        const pipeline = await api.createPipeline(saveTechnicalName, saveDisplayName, saveStages);
        if (draftToken === requestDraft && creating && loadedKey === 'new') {
          draftToken += 1;
          revision += 1;
          creating = false;
          selectedId = pipeline.id;
          loadedKey = pipeline.id;
          pendingCreatedId = pipeline.id;
          technicalName = pipeline.technical_name;
          displayName = pipeline.display_name ?? '';
          stages = JSON.parse(JSON.stringify(pipeline.stages)) as StageSpec[];
          baseline = JSON.stringify({ technicalName, displayName, stages });
          message = 'Pipeline created.';
          navigate(
            {
              view: 'setup',
              setupTab: 'pipelines',
              pipelineId: pipeline.id,
              pipelineNew: false,
            },
            { replace: true },
          );
        }
      } else if (targetId) {
        const pipeline = await api.updatePipeline(targetId, {
          technical_name: saveTechnicalName,
          display_name: saveDisplayName,
          stages: saveStages,
        });
        if (
          draftToken === requestDraft &&
          !creating &&
          selectedId === targetId &&
          loadedKey === targetId
        ) {
          revision += 1;
          technicalName = pipeline.technical_name;
          displayName = pipeline.display_name ?? '';
          stages = JSON.parse(JSON.stringify(pipeline.stages)) as StageSpec[];
          baseline = JSON.stringify({ technicalName, displayName, stages });
          message = 'Pipeline saved.';
        }
      }
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      saving = false;
    }
  }

  async function removeSelected() {
    if (!selectedId) return;
    if (!confirm(`Delete pipeline "${pipelineLabel({ technical_name: technicalName, display_name: displayName })}"? Queued and history snapshots are not affected.`)) return;
    error = '';
    message = '';
    try {
      const removedId = selectedId;
      await api.deletePipeline(removedId);
      const nextDeleted = new Set([...deletedIds, removedId]);
      deletedIds = nextDeleted;
      draftToken += 1;
      revision += 1;
      const remaining = state.pipelines.filter((pipeline) => !nextDeleted.has(pipeline.id));
      const next = remaining[0] ?? null;
      creating = false;
      if (next) {
        loadedKey = next.id;
        selectedId = next.id;
        technicalName = next.technical_name;
        displayName = next.display_name ?? '';
        stages = JSON.parse(JSON.stringify(next.stages)) as StageSpec[];
        baseline = JSON.stringify({ technicalName, displayName, stages });
      } else {
        loadedKey = '';
        selectedId = null;
        technicalName = '';
        displayName = '';
        stages = [];
        baseline = JSON.stringify({ technicalName, displayName, stages });
      }
      navigate(
        { view: 'setup', setupTab: 'pipelines', pipelineId: next?.id ?? null, pipelineNew: false },
        { replace: true },
      );
      message = 'Pipeline deleted.';
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    }
  }
</script>

<div class="setup-tab-content pipelines-page">
  <div class="split-layout pipeline-layout">
    <aside class="panel list-panel">
      <div class="list-panel-head">
        <h3>Pipelines</h3>
        <div class="list-panel-actions">
          <span class="count">{livePipelines.length}</span>
          <button type="button" class="primary small" disabled={saving} onclick={startNew}>
            + New pipeline
          </button>
        </div>
      </div>
      {#if livePipelines.length === 0}
        <div class="empty-state compact">
          <strong>No pipelines yet.</strong>
          <p>Create one to start adding jobs.</p>
        </div>
      {/if}
      <div class="side-list">
        {#each livePipelines as pipeline (pipeline.id)}
          <button
            type="button"
            class="side-item pipeline-item"
            class:active={!creating && selectedId === pipeline.id}
            onclick={() => selectPipeline(pipeline.id)}
          >
            <strong>{pipelineLabel(pipeline)}</strong>
            <span class="pipeline-meta">
              <span class="stage-pill">{pipeline.stages.length} stage{pipeline.stages.length === 1 ? '' : 's'}</span>
            </span>
          </button>
        {/each}
      </div>
    </aside>

    <section class="panel editor-panel">
      {#if creating || selectedId}
        {@const current = livePipelines.find((p) => p.id === selectedId)}
        <div class="panel-head editor-head">
          <h3>{creating ? 'New pipeline' : 'Edit pipeline'}</h3>
        </div>

        <div class="form-row identity-row">
          <label class="field">
            <span class="option-label">Technical name</span>
            <input
              type="text"
              bind:value={technicalName}
              placeholder="e.g. Upscale 4x"
              disabled={saving}
              oninput={() => (revision += 1)}
            />
            <span class="option-help">Used for the output filename suffix <code> - Enhanced (name)</code>.</span>
          </label>
          <label class="field">
            <span class="option-label">Display name (optional)</span>
            <input
              type="text"
              bind:value={displayName}
              placeholder="e.g. DVD Restoration"
              disabled={saving}
              oninput={() => (revision += 1)}
            />
            <span class="option-help">Shown in pickers and history; falls back to the technical name.</span>
          </label>
          {#if !creating && current}
            <div class="field slug-field">
              <span class="option-label">Folder (fixed)</span>
              <code class="readonly-value">{current.slug}</code>
            </div>
          {/if}
        </div>
        <p class="muted small editor-note">
          Stages run in order. Removing or reordering stages only affects jobs added afterwards.
        </p>

        <StagesEditor
          {stages}
          workers={workerSchemas}
          disabled={saving}
          onUpdate={(next) => {
            revision += 1;
            stages = next;
          }}
        />

        <div class="editor-save-bar" class:dirty>
          <div class="editor-feedback">
            {#if error}
              <p class="error">{error}</p>
            {:else if dirty}
              <span class="save-state dirty"><span class="dirty-dot"></span>Unsaved changes</span>
            {:else if message}
              <p class="success">{message}</p>
            {:else}
              <span class="save-state">No unsaved changes</span>
            {/if}
          </div>
          <div class="actions-row editor-actions">
            {#if !creating}
              <button
                type="button"
                class="danger small editor-delete"
                disabled={saving}
                onclick={removeSelected}
              >
                Delete pipeline
              </button>
            {/if}
            <button type="button" class="primary" disabled={saving} onclick={save}>
              {saving ? 'Saving…' : creating ? 'Create pipeline' : 'Save changes'}
            </button>
          </div>
        </div>
      {:else}
        <div class="empty-state">
          <strong>No pipeline selected</strong>
          <p>Select a pipeline on the left or create a new one.</p>
        </div>
      {/if}
    </section>
  </div>
</div>

<style>
  .pipelines-page {
    display: flex;
    flex-direction: column;
    gap: 1rem;
  }

  .pipeline-layout {
    max-width: none;
  }

  .list-panel-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
  }

  .list-panel-head h3 {
    margin: 0;
    font-size: 0.96rem;
  }

  .list-panel-actions {
    display: flex;
    align-items: center;
    gap: 0.45rem;
  }

  .pipeline-item {
    gap: 0.3rem;
  }

  .pipeline-meta {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.35rem;
  }

  .stage-pill {
    font-size: 0.7rem;
    color: var(--text-muted);
  }

  .editor-head {
    align-items: flex-start;
  }

  .dirty-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: #5a6677;
    display: inline-block;
  }

  .dirty .dirty-dot {
    background: var(--accent);
    box-shadow: 0 0 7px rgba(105, 167, 255, 0.55);
  }

  .identity-row {
    align-items: flex-start;
  }

  .slug-field {
    flex: 0 1 260px;
  }

  .editor-note {
    margin: -0.2rem 0 0;
  }

  .editor-save-bar {
    position: sticky;
    bottom: 0.75rem;
    z-index: 10;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.6rem 1rem;
    margin-top: 0.35rem;
    padding: 0.65rem 0.75rem;
    background: rgba(20, 26, 34, 0.95);
    backdrop-filter: blur(8px);
    border: 1px solid var(--border-soft);
    border-radius: var(--radius);
    box-shadow: 0 10px 30px rgba(0, 0, 0, 0.35);
  }

  .editor-save-bar.dirty {
    border-color: rgba(105, 167, 255, 0.32);
  }

  .editor-feedback :global(.error),
  .editor-feedback :global(.success) {
    margin: 0;
  }

  .save-state {
    display: inline-flex;
    align-items: center;
    gap: 0.42rem;
    font-size: 0.8rem;
    color: var(--text-muted);
  }

  .save-state.dirty {
    color: #dbeaff;
  }

  .editor-actions {
    margin: 0;
    align-items: center;
  }

  .editor-delete {
    border-color: rgba(226, 100, 100, 0.3);
    color: #e99a9a;
  }
</style>
