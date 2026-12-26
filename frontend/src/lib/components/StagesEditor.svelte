<script lang="ts">
  import { cleanStages } from '../api';
  import type { StageSpec, WorkerSchema } from '../types';
  import OptionField from './OptionField.svelte';

  export let stages: StageSpec[] = [];
  export let workers: WorkerSchema[] = [];
  export let disabled = false;
  export let onUpdate: (stages: StageSpec[]) => void = () => {};

  let addWorker = '';
  let dragIndex: number | null = null;
  let dragOverIndex: number | null = null;
  let keys: number[] = [];
  let nextKey = 0;
  let lastEmitted: StageSpec[] | null = null;

  $: if (!addWorker && workers.length > 0) addWorker = workers[0].id;
  $: syncKeys(stages);

  function syncKeys(list: StageSpec[]) {
    if (list === lastEmitted) return;
    keys = list.map(() => ++nextKey);
    lastEmitted = null;
  }

  function workerSpec(workerId: string): WorkerSchema | undefined {
    return workers.find((item) => item.id === workerId);
  }

  function notify(next: StageSpec[]) {
    const cleaned = cleanStages(next);
    lastEmitted = cleaned;
    onUpdate(cleaned);
  }

  function makeStage(workerId: string): StageSpec {
    const schema = workerSpec(workerId);
    const options: Record<string, unknown> = {};
    for (const option of schema?.options ?? []) {
      if (option.has_default) options[option.key] = structuredClone(option.default);
    }
    return {
      worker: workerId as StageSpec['worker'],
      options,
    };
  }

  function addStage() {
    if (!addWorker) return;
    keys = [...keys, ++nextKey];
    notify([...stages, makeStage(addWorker)]);
  }

  function removeStage(index: number) {
    keys = keys.filter((_, i) => i !== index);
    notify(stages.filter((_, i) => i !== index));
  }

  function startDrag(event: DragEvent, index: number) {
    if (disabled) return;
    dragIndex = index;
    event.dataTransfer?.setData('text/plain', String(index));
    if (event.dataTransfer) event.dataTransfer.effectAllowed = 'move';
  }

  function dragOverStage(event: DragEvent, index: number) {
    if (dragIndex === null) return;
    event.preventDefault();
    dragOverIndex = index;
  }

  function dropStage(event: DragEvent, targetIndex: number, after: boolean) {
    event.preventDefault();
    const from = dragIndex;
    dragIndex = null;
    dragOverIndex = null;
    if (from === null || from === targetIndex) return;
    const next = [...stages];
    const [moved] = next.splice(from, 1);
    let insertAt = targetIndex + (after ? 1 : 0);
    if (from < insertAt) insertAt -= 1;
    insertAt = Math.max(0, Math.min(next.length, insertAt));
    next.splice(insertAt, 0, moved);
    const nextKeys = [...keys];
    const [movedKey] = nextKeys.splice(from, 1);
    nextKeys.splice(insertAt, 0, movedKey);
    keys = nextKeys;
    notify(next);
  }

  function moveStage(index: number, delta: number) {
    const target = index + delta;
    if (target < 0 || target >= stages.length) return;
    const next = [...stages];
    [next[index], next[target]] = [next[target], next[index]];
    const nextKeys = [...keys];
    [nextKeys[index], nextKeys[target]] = [nextKeys[target], nextKeys[index]];
    keys = nextKeys;
    notify(next);
  }

  function replaceStage(index: number, stage: StageSpec) {
    const next = [...stages];
    next[index] = stage;
    notify(next);
  }

  function changeWorker(index: number, workerId: string) {
    replaceStage(index, makeStage(workerId));
  }

  function setOption(index: number, key: string, value: unknown) {
    const stage = stages[index];
    const options = { ...stage.options };
    if (value === undefined) delete options[key];
    else options[key] = value;
    replaceStage(index, { ...stage, options });
  }
</script>

<div class="stages-editor">
  {#if stages.length === 0}
    <div class="empty-state compact">
      <strong>No stages yet</strong>
      <p>Add at least one stage. Stages run from top to bottom.</p>
    </div>
  {/if}
  {#each stages as stage, index (keys[index])}
    <div
      class="stage-card"
      class:drag-over={dragOverIndex === index && dragIndex !== null}
      role="listitem"
      ondragover={(event) => dragOverStage(event, index)}
      ondragleave={() => (dragOverIndex = null)}
      ondrop={(event) => {
        const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
        dropStage(event, index, event.clientY > rect.top + rect.height / 2);
      }}
    >
      <div
        class="stage-head"
        draggable={!disabled}
        role="group"
        title="Drag to reorder stage"
        ondragstart={(event) => startDrag(event, index)}
        ondragend={() => {
          dragIndex = null;
          dragOverIndex = null;
        }}
      >
        <span class="stage-number">
          <span class="drag-handle" title="Drag to reorder">⋮⋮</span>
          Stage {index + 1}
        </span>
        <div class="stage-head-controls">
          <label class="inline-field worker-field">
            Worker
            <select
              disabled={disabled}
              value={stage.worker}
              onchange={(event) => changeWorker(index, event.currentTarget.value)}
            >
              {#each workers as worker}
                <option value={worker.id}>{worker.label}</option>
              {/each}
            </select>
          </label>
          <div class="stage-buttons">
            <button
              type="button"
              class="icon-button"
              title="Move up"
              aria-label={`Move stage ${index + 1} up`}
              disabled={disabled || index === 0}
              onclick={() => moveStage(index, -1)}
            >↑</button>
            <button
              type="button"
              class="icon-button"
              title="Move down"
              aria-label={`Move stage ${index + 1} down`}
              disabled={disabled || index === stages.length - 1}
              onclick={() => moveStage(index, 1)}
            >↓</button>
            <button
              type="button"
              class="icon-button danger"
              title="Remove stage"
              aria-label={`Remove stage ${index + 1}`}
              disabled={disabled}
              onclick={() => removeStage(index)}
            >✕</button>
          </div>
        </div>
      </div>
      <div class="options-grid">
        {#each workerSpec(stage.worker)?.options ?? [] as option (option.key)}
          <OptionField
            spec={option}
            value={stage.options[option.key]}
            {disabled}
            onValue={(value) => setOption(index, option.key, value)}
          />
        {/each}
      </div>
    </div>
  {/each}

  {#if !disabled}
    <div class="add-stage-row">
      <span class="add-stage-label">Add stage</span>
      <select bind:value={addWorker} aria-label="Worker for new stage">
        {#each workers as worker}
          <option value={worker.id}>{worker.label}</option>
        {/each}
      </select>
      <button type="button" class="secondary" onclick={addStage}>Add stage</button>
    </div>
  {/if}
</div>

<style>
  .stages-editor {
    gap: 0.65rem;
  }

  .stage-head {
    display: flex;
    flex-direction: row;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.55rem 0.85rem;
    cursor: grab;
  }

  .stage-head:active {
    cursor: grabbing;
  }

  .stage-number {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    font-size: 0.74rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.07em;
    color: var(--accent);
    white-space: nowrap;
  }

  .drag-handle {
    font-size: 0.92rem;
    color: var(--text-muted);
    letter-spacing: -2px;
  }

  .stage-head-controls {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.5rem 0.75rem;
    margin-left: auto;
  }

  .worker-field {
    font-size: 0.78rem;
  }

  .worker-field select {
    min-height: 32px;
    width: auto;
    min-width: 8.5rem;
    padding: 0.25rem 0.5rem;
    font-size: 0.82rem;
  }

  .stage-buttons {
    display: flex;
    align-items: center;
    gap: 0.15rem;
    margin-left: 0;
  }

  .options-grid {
    padding-top: 0.6rem;
    border-top: 1px solid var(--border-soft);
  }

  .add-stage-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.5rem;
    padding: 0.6rem;
    border: 1px dashed var(--border);
    border-radius: var(--radius-sm);
    background: rgba(255, 255, 255, 0.01);
  }

  .add-stage-label {
    font-size: 0.78rem;
    font-weight: 600;
    color: var(--text-muted);
    margin-right: 0.15rem;
  }

  .add-stage-row select {
    width: auto;
    min-width: 10rem;
    max-width: 220px;
    min-height: 32px;
    padding: 0.25rem 0.5rem;
    font-size: 0.82rem;
  }

  .add-stage-row button {
    min-height: 32px;
    font-size: 0.8rem;
  }
</style>
