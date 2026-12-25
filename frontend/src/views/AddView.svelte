<script lang="ts">
  import { api } from '../lib/api';
  import LibraryPicker from '../lib/components/LibraryPicker.svelte';
  import { basename } from '../lib/format';
  import type { AppState, LibraryEntry } from '../lib/types';

  export let state: AppState;

  let sourceMode: 'local' | 'url' = 'local';
  let selectedFile: string | null = null;
  let url = '';
  let pipelineId = '';
  let queue: 'normal' | 'priority' = 'normal';
  let outputName = '';
  let error = '';
  let message = '';
  let submitting = false;

  $: if (!pipelineId && state.pipelines.length > 0) pipelineId = state.pipelines[0].id;
  $: if (pipelineId && !state.pipelines.some((p) => p.id === pipelineId)) {
    pipelineId = state.pipelines[0]?.id ?? '';
  }
  $: selectedPipeline = state.pipelines.find((p) => p.id === pipelineId);
  $: localStem =
    sourceMode === 'local' && selectedFile
      ? basename(selectedFile).replace(/\.mkv$/i, '')
      : '';
  $: predictedOutput = selectedPipeline
    ? outputName.trim()
      ? `${selectedPipeline.slug}/outputs/${outputName.trim()}`
      : localStem
        ? `${selectedPipeline.slug}/outputs/${localStem}.mkv`
        : sourceMode === 'url'
          ? `${selectedPipeline.slug}/outputs/<name from URL>.mkv`
          : null
    : null;

  function pickFile(entry: LibraryEntry) {
    selectedFile = entry.relpath;
    error = '';
    message = '';
  }

  async function submit() {
    error = '';
    message = '';
    if (!pipelineId) {
      error = 'Choose a pipeline first.';
      return;
    }
    const source: Record<string, string> =
      sourceMode === 'local'
        ? { type: 'local', path: selectedFile ?? '' }
        : { type: 'url', url: url.trim() };
    if (sourceMode === 'local' && !selectedFile) {
      error = 'Select an MKV file from the library.';
      return;
    }
    if (sourceMode === 'url' && !/^https?:\/\//.test(url.trim())) {
      error = 'Enter an http(s) URL.';
      return;
    }
    submitting = true;
    try {
      const created = (await api.createItem(
        source,
        pipelineId,
        queue,
        outputName.trim() || undefined,
      )) as { output_relpath: string; status: string; id: string };
      message =
        created.status === 'downloading'
          ? `Added URL download → ${created.output_relpath}`
          : `Added to ${queue} queue → ${created.output_relpath}`;
      url = '';
      outputName = '';
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      submitting = false;
    }
  }
</script>

<div class="page narrow-page">
  <div class="panel">
    <h2>Add item</h2>
    <div class="segmented">
      <button type="button" class:active={sourceMode === 'local'} onclick={() => (sourceMode = 'local')}>
        Library file
      </button>
      <button type="button" class:active={sourceMode === 'url'} onclick={() => (sourceMode = 'url')}>
        URL
      </button>
    </div>

    {#if sourceMode === 'local'}
      <p class="muted small">Selected source: <code>{selectedFile ?? 'none'}</code></p>
      <LibraryPicker onSelect={pickFile} selectedPath={selectedFile} />
    {:else}
      <label class="field">
        <span class="option-label">Video URL</span>
        <input
          type="url"
          placeholder="https://example.com/video or a yt-dlp supported page"
          bind:value={url}
        />
        <span class="option-help">
          Downloaded immediately into downloads/ in the shared library. Downloads are not limited by
          time windows.
        </span>
      </label>
    {/if}

    <div class="form-grid">
      <label class="field">
        <span class="option-label">Pipeline</span>
        <select bind:value={pipelineId}>
          {#each state.pipelines as pipeline}
            <option value={pipeline.id}>{pipeline.name}</option>
          {/each}
        </select>
        {#if selectedPipeline}
          <span class="option-help">
            {selectedPipeline.stages.map((stage) => stage.worker).join(' → ')} · output folder
            <code>{selectedPipeline.slug}/outputs/</code>
          </span>
        {/if}
      </label>
      <label class="field">
        <span class="option-label">Queue</span>
        <select bind:value={queue}>
          <option value="normal">Normal</option>
          <option value="priority">Priority</option>
        </select>
        <span class="option-help">Priority items preempt normal work at the next checkpoint.</span>
      </label>
      <label class="field">
        <span class="option-label">Output filename (optional)</span>
        <input type="text" placeholder="default from source name" bind:value={outputName} />
        <span class="option-help">Must end in .mkv and stay inside the pipeline's outputs folder.</span>
      </label>
    </div>

    {#if predictedOutput}
      <p class="output-preview">
        Predicted output: <code>{predictedOutput}</code>
        <span class="muted small">(a numeric suffix is added automatically if that name is already taken)</span>
      </p>
    {/if}
    {#if state.pipelines.length === 0}
      <p class="warning">No pipelines exist yet. Create one in the Pipelines view first.</p>
    {/if}
    {#if error}<p class="error">{error}</p>{/if}
    {#if message}<p class="success">{message}</p>{/if}
    <div class="actions-row">
      <button
        type="button"
        class="primary"
        disabled={submitting || state.pipelines.length === 0}
        onclick={submit}
      >
        {submitting ? 'Adding…' : 'Add item'}
      </button>
    </div>
  </div>
</div>
