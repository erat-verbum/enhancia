<script lang="ts">
  import { api } from '../api';
  import { formatDateTime, formatDuration, statusLabel } from '../format';
  import type { AppState, Item, StageSpec } from '../types';
  import InspectorDrawer from './InspectorDrawer.svelte';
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
  $: editable = item.can_edit;

  function workerLabel(workerId: string): string {
    return state.workers.find((worker) => worker.id === workerId)?.label ?? workerId;
  }

  function optionLabel(workerId: string, key: string): string {
    const schema = state.workers.find((worker) => worker.id === workerId)?.schema;
    return schema?.options.find((option) => option.key === key)?.label ?? key;
  }

  function formatOptionValue(value: unknown): string {
    if (Array.isArray(value)) return value.length ? value.join(', ') : '(all eligible)';
    if (typeof value === 'boolean') return value ? 'true' : 'false';
    return String(value);
  }

  function usePipeline(pipelineId: string) {
    selectedPipelineId = pipelineId;
    const pipeline = state.pipelines.find((entry) => entry.id === pipelineId);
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

<InspectorDrawer
  title={item.label}
  subtitle={`${item.kind === 'full' ? 'Full-run job' : 'Preview render'} · ${item.pipeline_snapshot.name}`}
  panelClass="item-inspector pipeline-inspect-modal"
  {onClose}
>
  <div class="inspector-summary">
    <div class="inspector-status-row">
      <span class={`badge status-${item.status}`}>{statusLabel(item.status)}</span>
      {#if item.queue}
        <span class="queue-chip">{item.queue}</span>
      {/if}
      {#if item.wait_reason}
        <span class="wait-reason">{item.wait_reason}</span>
      {/if}
      <span class="muted small">{Math.round(item.percent)}%</span>
      {#if item.eta_seconds !== null}
        <span class="muted small">ETA {formatDuration(item.eta_seconds)}</span>
      {/if}
    </div>
    <div class="progress-track">
      <div
        class="progress-fill"
        class:paused-fill={item.status === 'paused' || item.status === 'waiting_schedule'}
        style={`width: ${Math.max(0, Math.min(100, item.percent))}%`}
      ></div>
    </div>
    {#if item.error}<p class="error">{item.error}</p>{/if}
  </div>

  {#if editable}
    <section class="inspector-section">
      <h3>Edit job</h3>
      <p class="muted small">Editable only before the first stage starts. Saving replaces the snapshot for this job.</p>
      <div class="form-grid">
        <label class="field">
          <span class="option-label">Pipeline template</span>
          <select
            value={selectedPipelineId}
            onchange={(event) => usePipeline(event.currentTarget.value)}
            disabled={saving}
          >
            {#if item.pipeline_snapshot.pipeline_id === null}
              <option value="">Custom (current snapshot)</option>
            {/if}
            {#each state.pipelines as pipeline}
              <option value={pipeline.id}>{pipeline.name}</option>
            {/each}
          </select>
        </label>
        <label class="field">
          <span class="option-label">Output filename</span>
          <input type="text" bind:value={outputName} disabled={saving} />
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
    </section>
  {/if}

  <section class="inspector-section">
    <h3>Job details</h3>
    <div class="detail-grid">
      <div>
        <span class="detail-label">Source</span>
        <code>{item.source_relpath}</code>
      </div>
      {#if item.source_url}
        <div>
          <span class="detail-label">Source URL</span>
          <code>{item.source_url}</code>
        </div>
      {/if}
      <div>
        <span class="detail-label">Output</span>
        <code>{item.output_relpath}</code>
      </div>
      <div>
        <span class="detail-label">Stage</span>
        {Math.min(item.stage_index + 1, Math.max(1, item.stages.length))} of {item.stages.length}
      </div>
      <div>
        <span class="detail-label">Created</span>{formatDateTime(item.created_at)}
      </div>
      <div>
        <span class="detail-label">Started</span>{formatDateTime(item.started_at)}
      </div>
      <div>
        <span class="detail-label">Finished</span>{formatDateTime(item.finished_at)}
      </div>
      {#if item.kind === 'full'}
        <div>
          <span class="detail-label">Queue</span>{item.queue === 'priority'
            ? 'Priority'
            : item.queue === 'normal'
              ? 'Normal'
              : '—'}
        </div>
      {/if}
    </div>
  </section>

  {#if item.stages.length > 0}
    <section class="inspector-section">
      <h3>Live stages</h3>
      <div class="stage-history">
        {#each item.stages as stage}
          <div class="stage-history-row">
            <span class={`badge status-${stage.status}`}>{statusLabel(stage.status)}</span>
            <strong>{stage.index + 1}. {workerLabel(stage.worker)}</strong>
            <span>{Math.round(stage.percent)}%</span>
            {#if stage.eta_seconds !== null}<span>ETA {formatDuration(stage.eta_seconds)}</span>{/if}
            {#if stage.worker_offline}<span class="wait-reason">worker offline</span>{/if}
            {#if stage.error}<span class="error small">{stage.error}</span>{/if}
          </div>
        {/each}
      </div>
    </section>
  {/if}

  <section class="inspector-section snapshot-stages">
    <h3>Pipeline used for {item.label}</h3>
    <div class="detail-grid">
      <div>
        <span class="detail-label">Name</span>
        <strong>{item.pipeline_snapshot.name}</strong>
      </div>
      <div>
        <span class="detail-label">Type</span>
        {item.pipeline_snapshot.pipeline_id ? 'Named pipeline snapshot' : 'Custom ad-hoc stages'}
      </div>
      <div>
        <span class="detail-label">Slug</span>
        <code>{item.pipeline_snapshot.slug}</code>
      </div>
      <div>
        <span class="detail-label">Stages</span>
        {item.pipeline_snapshot.stages.length}
      </div>
    </div>
    {#if item.pipeline_snapshot.pipeline_id}
      <p class="muted small">
        Snapshotted when this job was added or edited; later pipeline template changes do not alter it.
      </p>
    {/if}
    {#each item.pipeline_snapshot.stages as stage, index}
      <div class="snapshot-stage">
        <div class="stage-head">
          <strong>Stage {index + 1}: {workerLabel(stage.worker)}</strong>
          <code>{stage.worker}</code>
        </div>
        {#if Object.keys(stage.options).length > 0}
          <div class="snapshot-options">
            {#each Object.entries(stage.options) as [key, value]}
              <div class="snapshot-option-row">
                <span>{optionLabel(stage.worker, key)}</span>
                <code>{formatOptionValue(value)}</code>
              </div>
            {/each}
          </div>
        {:else}
          <p class="muted small">No options.</p>
        {/if}
      </div>
    {/each}
  </section>
</InspectorDrawer>
