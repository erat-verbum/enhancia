<script lang="ts">
  import StagesEditor from './StagesEditor.svelte';
  import type { AppState, CandidateDraft } from '../types';

  export let candidate: CandidateDraft;
  export let state: AppState;
  export let index: number;
  export let disabled = false;
  export let onRemove: () => void;

  $: workerSchemas = state.workers.map((worker) => worker.schema);
  $: if (candidate.mode === 'template' && !candidate.pipeline_id && state.pipelines.length > 0) {
    candidate.pipeline_id = state.pipelines[0].id;
  }
</script>

<div class="candidate-card">
  <div class="candidate-head">
    <strong>Candidate {index + 1}</strong>
    <button type="button" class="icon-button danger" title="Remove candidate" disabled={disabled} onclick={onRemove}>
      ✕
    </button>
  </div>
  <div class="form-grid">
    <label class="field">
      <span class="option-label">Label</span>
      <input type="text" placeholder={`Config ${index + 1}`} bind:value={candidate.label} disabled={disabled} />
    </label>
    <label class="field">
      <span class="option-label">Configuration source</span>
      <select bind:value={candidate.mode} disabled={disabled}>
        <option value="template">Named pipeline template</option>
        <option value="custom">Ad-hoc stages and options</option>
      </select>
    </label>
    {#if candidate.mode === 'template'}
      <label class="field">
        <span class="option-label">Pipeline template</span>
        <select bind:value={candidate.pipeline_id} disabled={disabled}>
          {#each state.pipelines as pipeline}
            <option value={pipeline.id}>{pipeline.name}</option>
          {/each}
        </select>
      </label>
    {/if}
  </div>
  {#if candidate.mode === 'custom'}
    <StagesEditor
      stages={candidate.stages}
      workers={workerSchemas}
      {disabled}
      onUpdate={(next) => (candidate.stages = next)}
    />
  {/if}
</div>
