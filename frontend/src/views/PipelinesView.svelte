<script lang="ts">
  import { api } from '../lib/api';
  import StagesEditor from '../lib/components/StagesEditor.svelte';
  import type { AppState, StageSpec } from '../lib/types';

  export let state: AppState;

  let selectedId: string | null = null;
  let creating = false;
  let name = '';
  let stages: StageSpec[] = [];
  let error = '';
  let message = '';
  let saving = false;
  let deletedIds = new Set<string>();
  let revision = 0;

  $: workers = state.workers;
  $: workerSchemas = workers.map((worker) => worker.schema);
  $: livePipelines = state.pipelines.filter((pipeline) => !deletedIds.has(pipeline.id));
  $: if (!creating && selectedId === null && livePipelines.length > 0) {
    loadPipeline(livePipelines[0].id, state);
  }

  function loadPipeline(id: string, from: AppState = state) {
    const pipeline = from.pipelines.find((p) => p.id === id);
    if (!pipeline) return;
    revision += 1;
    selectedId = id;
    creating = false;
    name = pipeline.name;
    stages = JSON.parse(JSON.stringify(pipeline.stages)) as StageSpec[];
    error = '';
    message = '';
  }

  function startNew() {
    revision += 1;
    creating = true;
    selectedId = null;
    name = '';
    stages = [];
    error = '';
    message = '';
  }

  async function save() {
    const requestRevision = revision;
    const wasCreating = creating;
    const targetId = selectedId;
    const saveName = name;
    const saveStages = JSON.parse(JSON.stringify(stages)) as StageSpec[];
    saving = true;
    error = '';
    message = '';
    try {
      if (wasCreating) {
        const pipeline = await api.createPipeline(saveName, saveStages);
        if (revision === requestRevision && creating === wasCreating) {
          revision += 1;
          creating = false;
          selectedId = pipeline.id;
          name = pipeline.name;
          stages = JSON.parse(JSON.stringify(pipeline.stages)) as StageSpec[];
          message = 'Pipeline created.';
        }
      } else if (targetId) {
        const pipeline = await api.updatePipeline(targetId, { name: saveName, stages: saveStages });
        if (revision === requestRevision && !creating && selectedId === targetId) {
          name = pipeline.name;
          stages = JSON.parse(JSON.stringify(pipeline.stages)) as StageSpec[];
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
    if (!confirm(`Delete pipeline "${name}"? Queued and history snapshots are not affected.`)) return;
    error = '';
    try {
      const removedId = selectedId;
      await api.deletePipeline(removedId);
      deletedIds = new Set([...deletedIds, removedId]);
      revision += 1;
      selectedId = null;
      creating = false;
      name = '';
      stages = [];
      message = 'Pipeline deleted.';
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    }
  }
</script>

<div class="split-layout">
  <aside class="panel list-panel">
    <div class="panel-head">
      <h2>Pipelines</h2>
      <button type="button" onclick={startNew}>+ New</button>
    </div>
    {#if livePipelines.length === 0}
      <p class="muted">No pipelines yet. Create one to start adding jobs.</p>
    {/if}
    <div class="side-list">
      {#each livePipelines as pipeline (pipeline.id)}
        <button
          type="button"
          class="side-item"
          class:active={!creating && selectedId === pipeline.id}
          onclick={() => loadPipeline(pipeline.id)}
        >
          <strong>{pipeline.name}</strong>
          <span class="muted small">{pipeline.slug} · {pipeline.stages.length} stage{pipeline.stages.length === 1 ? '' : 's'}</span>
        </button>
      {/each}
    </div>
  </aside>

  <section class="panel editor-panel">
    {#if creating || selectedId}
      <div class="panel-head">
        <h2>{creating ? 'New pipeline' : 'Edit pipeline'}</h2>
        {#if !creating}
          <button type="button" class="danger" onclick={removeSelected}>Delete</button>
        {/if}
      </div>
      <div class="form-row">
        <label class="field">
          <span class="option-label">Name</span>
          <input
            type="text"
            bind:value={name}
            placeholder="e.g. DVD Restoration"
            oninput={() => (revision += 1)}
          />
        </label>
        {#if !creating}
          {@const current = livePipelines.find((p) => p.id === selectedId)}
          {#if current}
            <div class="field">
              <span class="option-label">Slug (fixed)</span>
              <code class="readonly-value">{current.slug}</code>
            </div>
          {/if}
        {/if}
      </div>
      <p class="muted small">
        Stages run in order. New items snapshot this definition when added; editing here affects
        only items added afterwards.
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
      {#if error}<p class="error">{error}</p>{/if}
      {#if message}<p class="success">{message}</p>{/if}
      <div class="actions-row">
        <button type="button" class="primary" disabled={saving} onclick={save}>
          {saving ? 'Saving…' : creating ? 'Create pipeline' : 'Save changes'}
        </button>
      </div>
    {:else}
      <p class="muted">Select a pipeline on the left or create a new one.</p>
    {/if}
  </section>
</div>
