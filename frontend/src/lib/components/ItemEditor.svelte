<script lang="ts">
  import { api } from '../api';
  import type { AppState, Item, StageSpec } from '../types';
  import StagesEditor from './StagesEditor.svelte';

  export let item: Item;
  export let state: AppState;
  export let onClose: () => void;
  export let onSaved: () => void;

  let selectedPipelineId = item.pipeline_snapshot.pipeline_id ?? '';
  const initialPipelineId = selectedPipelineId;
  let stages: StageSpec[] = JSON.parse(JSON.stringify(item.pipeline_snapshot.stages)) as StageSpec[];
  const initialOutputName = item.output_relpath.split('/').pop() ?? '';
  let outputName = initialOutputName;
  let error = '';
  let saving = false;

  $: workerSchemas = state.workers.map((worker) => worker.schema);

  function usePipeline(pipelineId: string) {
    selectedPipelineId = pipelineId;
    const pipeline = state.pipelines.find((p) => p.id === pipelineId);
    if (pipeline) {
      stages = JSON.parse(JSON.stringify(pipeline.stages)) as StageSpec[];
    }
  }

  async function save() {
    saving = true;
    error = '';
    try {
      const pipelineChanged = selectedPipelineId !== initialPipelineId;
      const outputChanged = outputName !== initialOutputName;
      await api.patchItem(item.id, {
        pipeline_id: pipelineChanged && selectedPipelineId ? selectedPipelineId : undefined,
        stages,
        output_name: pipelineChanged || outputChanged ? outputName : undefined,
      });
      onSaved();
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      saving = false;
    }
  }
</script>

<div
  class="modal-backdrop"
  role="presentation"
  onclick={onClose}
  onkeydown={(event) => event.key === 'Escape' && onClose()}
>
  <div
    class="modal card"
    role="dialog"
    aria-modal="true"
    tabindex="-1"
    onclick={(event) => event.stopPropagation()}
  >
    <div class="panel-head">
      <h2>Edit queued item</h2>
      <button type="button" class="icon-button" onclick={onClose}>✕</button>
    </div>
    <p class="muted small">
      Editable only before the first stage starts. Editing the pipeline re-snapshots this item.
    </p>
    <div class="form-grid">
      <label class="field">
        <span class="option-label">Pipeline template</span>
        <select
          value={selectedPipelineId}
          onchange={(event) => usePipeline(event.currentTarget.value)}
        >
          {#if item.pipeline_snapshot.pipeline_id === null}
            <option value="">Custom (current snapshot)</option>
          {/if}
          {#each state.pipelines as pipeline}
            <option value={pipeline.id}>{pipeline.name}</option>
          {/each}
        </select>
        {#if selectedPipelineId}
          <span class="option-help">Selecting a template replaces the stages below with its stages.</span>
        {/if}
      </label>
      <label class="field">
        <span class="option-label">Output filename</span>
        <input type="text" bind:value={outputName} />
      </label>
    </div>
    <StagesEditor {stages} workers={workerSchemas} disabled={saving} onUpdate={(next) => (stages = next)} />
    {#if error}<p class="error">{error}</p>{/if}
    <div class="actions-row">
      <button type="button" class="primary" disabled={saving} onclick={save}>
        {saving ? 'Saving…' : 'Save item'}
      </button>
      <button type="button" class="secondary" disabled={saving} onclick={onClose}>Cancel</button>
    </div>
  </div>
</div>
