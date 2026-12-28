<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { api, candidatePayload } from '../api';
  import { basename, formatBytes, pipelineLabel } from '../format';
  import { jellyfinItemIdFromSource, jellyfinSource, navigate } from '../router';
  import { pendingPreviewSession } from '../stores';
  import type {
    AppState,
    CandidateDraft,
    JellyfinItem,
    LibraryEntry,
    PreviewSession,
    StageSpec,
  } from '../types';
  import CandidateEditor from './CandidateEditor.svelte';
  import JellyfinPicker from './JellyfinPicker.svelte';
  import LibraryPicker from './LibraryPicker.svelte';
  import Modal from './Modal.svelte';
  import SourceRangePicker from './SourceRangePicker.svelte';

  export let state: AppState;
  export let initialMode: 'full' | 'preview' = 'full';
  export let initialSource: string | null = null;
  export let initialJellyfinLibrary = '';
  export let onClose: () => void;

  const initialJellyfinId = jellyfinItemIdFromSource(initialSource);
  const initialIsUrl = Boolean(initialSource && /^https?:\/\//i.test(initialSource));
  let mode: 'full' | 'preview' = initialMode;
  let sourceMode: 'local' | 'upload' | 'url' | 'jellyfin' = initialJellyfinId
    ? 'jellyfin'
    : initialIsUrl
      ? 'url'
      : 'local';
  let selectedFile: string | null =
    initialJellyfinId || initialIsUrl ? null : initialSource || null;
  let selectedJellyfin: JellyfinItem | null = null;
  let jellyfinSourceId = initialJellyfinId ?? '';
  let jellyfinLibraryId = initialJellyfinLibrary;
  let jellyfinLoading = false;
  let jellyfinLoadToken = 0;
  let uploadFile: File | null = null;
  let uploadRel = '';
  let uploading = false;
  let uploadToken = 0;
  let fileInput: HTMLInputElement;
  let sourceName = '';
  let url = initialIsUrl ? initialSource ?? '' : '';
  let pipelineId = '';
  let queue: 'normal' | 'priority' = 'normal';
  let outputName = '';
  let jellyfinRenameOriginal = false;
  let timestamp = 0;
  let duration = 5;
  let draftKey = 0;
  let candidates: CandidateDraft[] = [blankCandidate(0)];
  let error = '';
  let message = '';
  let submitting = false;

  onMount(() => {
    if (!initialJellyfinId || !state.jellyfin.configured) return;
    const token = ++jellyfinLoadToken;
    jellyfinLoading = true;
    api
      .jellyfinItem(initialJellyfinId)
      .then((item) => {
        if (token !== jellyfinLoadToken) return;
        selectedJellyfin = item;
      })
      .catch((exc) => {
        if (token !== jellyfinLoadToken) return;
        error = exc instanceof Error ? exc.message : String(exc);
      })
      .finally(() => {
        if (token === jellyfinLoadToken) jellyfinLoading = false;
      });
  });

  onDestroy(() => {
    jellyfinLoadToken += 1;
  });

  $: if (!pipelineId && state.pipelines.length > 0) pipelineId = state.pipelines[0].id;
  $: if (pipelineId && !state.pipelines.some((p) => p.id === pipelineId)) {
    pipelineId = state.pipelines[0]?.id ?? '';
  }
  $: selectedPipeline = state.pipelines.find((p) => p.id === pipelineId);
  $: localStem =
    sourceMode === 'local' && selectedFile
      ? basename(selectedFile).replace(/\.mkv$/i, '')
      : '';
  $: uploadStem =
    sourceMode === 'upload' && uploadFile ? uploadFile.name.replace(/\.mkv$/i, '') : '';
  $: jellyfinStem =
    sourceMode === 'jellyfin' && selectedJellyfin
      ? selectedJellyfin.filename.replace(/\.mkv$/i, '')
      : '';
  $: customSourceStem =
    sourceMode !== 'local' && sourceName.trim() && /\.mkv$/i.test(sourceName.trim())
      ? sourceName.trim().replace(/\.mkv$/i, '')
      : '';
  $: sourceStem = customSourceStem || localStem || uploadStem || jellyfinStem;
  $: enhancedSuffix = selectedPipeline
    ? ` - Enhanced (${selectedPipeline.technical_name}).mkv`
    : '';
  $: predictedOutput = selectedPipeline
    ? outputName.trim()
      ? `${selectedPipeline.slug}/outputs/${outputName.trim()}`
      : sourceStem
        ? `${selectedPipeline.slug}/outputs/${sourceStem}${enhancedSuffix}`
        : sourceMode === 'url'
          ? `${selectedPipeline.slug}/outputs/<name from URL>${enhancedSuffix}`
          : sourceMode === 'jellyfin'
            ? `${selectedPipeline.slug}/outputs/<Jellyfin filename>${enhancedSuffix}`
            : null
    : null;
  $: jellyfinStemPreview = selectedJellyfin
    ? selectedJellyfin.canonical_stem ||
      selectedJellyfin.filename.replace(/\.mkv$/i, '')
    : '';
  $: jellyfinOriginalPreview = `${jellyfinStemPreview || '<movie>'} - Original.mkv`;
  $: hasSource = sourceMode === 'local'
    ? Boolean(selectedFile)
    : sourceMode === 'upload'
      ? Boolean(uploadFile)
      : sourceMode === 'jellyfin'
        ? Boolean(state.jellyfin.configured && selectedJellyfin?.mkv)
        : url.trim().length > 0;
  const initialDir =
    initialSource && !/^https?:\/\//i.test(initialSource) && initialSource.includes('/')
      ? initialSource.slice(0, initialSource.lastIndexOf('/'))
      : '';
  $: previewSourceRel =
    sourceMode === 'local' ? selectedFile : sourceMode === 'upload' ? uploadRel : '';

  function blankCandidate(index: number): CandidateDraft {
    return {
      key: ++draftKey,
      label: `Candidate ${index + 1}`,
      mode: 'template',
      pipeline_id: state.pipelines[0]?.id ?? '',
      stages: [],
    };
  }

  function blankCustomStages(): StageSpec[] {
    const schema = state.workers.find((worker) => worker.id === 'realviformer')?.schema;
    const options: Record<string, unknown> = {};
    for (const option of schema?.options ?? []) {
      if (option.has_default) options[option.key] = structuredClone(option.default);
    }
    return [
      {
        worker: (schema?.id ?? 'realviformer') as StageSpec['worker'],
        options,
      },
    ];
  }

  function addCandidate(kind: 'template' | 'custom') {
    const draft = blankCandidate(candidates.length);
    draft.mode = kind;
    if (kind === 'custom') draft.stages = blankCustomStages();
    candidates = [...candidates, draft];
  }

  function removeCandidate(index: number) {
    candidates = candidates.filter((_, i) => i !== index);
  }

  function routeSourceValue(): string | null {
    if (sourceMode === 'local') return selectedFile;
    if (sourceMode === 'url') return url.trim() || null;
    if (sourceMode === 'jellyfin') {
      if (selectedJellyfin) return jellyfinSource(selectedJellyfin.id);
      if (jellyfinSourceId) return jellyfinSource(jellyfinSourceId);
    }
    return null;
  }

  function syncComposerRoute() {
    const source = routeSourceValue();
    navigate(
      {
        newJob: mode === 'full',
        previewNew: mode === 'preview',
        jobSource: source,
        previewSource: source,
        jellyfinLibrary: jellyfinLibraryId,
      },
      { replace: true },
    );
  }

  function setMode(next: 'full' | 'preview') {
    mode = next;
    error = '';
    message = '';
    syncComposerRoute();
  }

  function setSourceMode(next: 'local' | 'upload' | 'url' | 'jellyfin') {
    sourceMode = next;
    sourceName = '';
    error = '';
    message = '';
    syncComposerRoute();
  }

  function handleJellyfinSelect(item: JellyfinItem) {
    jellyfinLoadToken += 1;
    jellyfinLoading = false;
    selectedJellyfin = item;
    jellyfinSourceId = item.id;
    error = '';
    message = '';
    syncComposerRoute();
  }

  function handleJellyfinLibraryChange(libraryId: string, userInitiated = false) {
    jellyfinLibraryId = libraryId;
    if (userInitiated) {
      jellyfinLoadToken += 1;
      jellyfinLoading = false;
      selectedJellyfin = null;
      jellyfinSourceId = '';
      error = '';
      message = '';
    }
    syncComposerRoute();
  }

  function handleUrlInput() {
    if (sourceMode === 'url') syncComposerRoute();
  }

  function jellyfinSourceError(): string | null {
    if (!state.jellyfin.configured) {
      return 'Configure Jellyfin in Setup → Schedule & Workers first.';
    }
    if (!selectedJellyfin) return 'Select a Jellyfin item first.';
    if (!selectedJellyfin.mkv) return 'Only MKV Jellyfin items can be processed.';
    if (sourceName.trim() && !/\.mkv$/i.test(sourceName.trim())) {
      return 'Source filename must end in .mkv.';
    }
    return null;
  }

  function pickFile(entry: LibraryEntry) {
    selectedFile = entry.relpath;
    error = '';
    message = '';
    syncComposerRoute();
  }

  function handleFileChanged(oldRel: string, newRel: string | null) {
    if (selectedFile === oldRel) {
      selectedFile = newRel;
      if (!newRel) {
        error = 'The selected source file was deleted.';
        message = '';
      }
      if (sourceMode === 'local') syncComposerRoute();
    }
    if (uploadRel === oldRel) uploadRel = newRel ?? '';
  }

  function pickUpload(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    const file = input.files?.[0] ?? null;
    uploadFile = file;
    uploadRel = '';
    error = '';
    message = '';
    if (file && !/\.mkv$/i.test(file.name)) {
      error = 'Choose an MKV file to upload.';
      uploadFile = null;
      input.value = '';
    }
  }

  function handleUploadNameInput() {
    if (sourceMode === 'upload' && uploadRel) {
      uploadRel = '';
      message = '';
    }
  }

  async function uploadSelectedFile(): Promise<string | null> {
    if (!uploadFile || !/\.mkv$/i.test(uploadFile.name)) {
      error = 'Choose an MKV file to upload.';
      return null;
    }
    const chosenName = sourceName.trim();
    if (chosenName && !/\.mkv$/i.test(chosenName)) {
      error = 'Source filename must end in .mkv.';
      return null;
    }
    const token = ++uploadToken;
    uploading = true;
    try {
      const uploaded = await api.uploadLibraryFile(uploadFile, chosenName || undefined);
      if (token !== uploadToken) return null;
      uploadRel = uploaded.relpath;
      return uploaded.relpath;
    } catch (exc) {
      if (token !== uploadToken) return null;
      uploadRel = '';
      error = exc instanceof Error ? exc.message : String(exc);
      return null;
    } finally {
      if (token === uploadToken) uploading = false;
    }
  }

  async function uploadSourceForPreview() {
    error = '';
    message = '';
    const rel = await uploadSelectedFile();
    if (rel) {
      message = `Uploaded ${rel}. Adjust the preview range, then create the session.`;
    }
  }

  function payloadCandidates() {
    return candidates.map((candidate, index) =>
      candidatePayload(candidate, `Candidate ${index + 1}`),
    );
  }

  async function submit() {
    error = '';
    message = '';
    if (mode === 'full') {
      await submitFull();
    } else {
      await submitPreview();
    }
  }

  async function submitFull() {
    if (!pipelineId) {
      error = 'Choose a pipeline first.';
      return;
    }
    if (sourceMode === 'local' && !selectedFile) {
      error = 'Select an MKV file from the library.';
      return;
    }
    if (sourceMode === 'upload' && !uploadFile) {
      error = 'Choose an MKV file to upload.';
      return;
    }
    if (sourceMode === 'upload' && !/\.mkv$/i.test(uploadFile?.name ?? '')) {
      error = 'Choose an MKV file to upload.';
      return;
    }
    if (sourceMode === 'url' && !/^https?:\/\//.test(url.trim())) {
      error = 'Enter an http(s) URL.';
      return;
    }
    if (sourceMode === 'jellyfin') {
      const sourceError = jellyfinSourceError();
      if (sourceError) {
        error = sourceError;
        return;
      }
    }
    if (
      sourceMode !== 'local' &&
      sourceName.trim() &&
      !/\.mkv$/i.test(sourceName.trim())
    ) {
      error = 'Source filename must end in .mkv.';
      return;
    }
    submitting = true;
    try {
      if (sourceMode === 'upload') {
        await api.uploadItem(
          uploadFile as File,
          pipelineId,
          queue,
          outputName.trim() || undefined,
          sourceName.trim() || undefined,
        );
      } else if (sourceMode === 'jellyfin') {
        await api.createItem(
          { type: 'jellyfin', item_id: selectedJellyfin?.id ?? '' },
          pipelineId,
          queue,
          outputName.trim() || undefined,
          sourceName.trim() || undefined,
          jellyfinRenameOriginal,
        );
      } else {
        await api.createItem(
          sourceMode === 'local'
            ? { type: 'local', path: selectedFile ?? '' }
            : { type: 'url', url: url.trim() },
          pipelineId,
          queue,
          outputName.trim() || undefined,
          sourceMode === 'local' ? undefined : sourceName.trim() || undefined,
        );
      }
      navigate(
        {
          view: 'work',
          newJob: false,
          previewNew: false,
          jobSource: null,
          previewSource: null,
          compare: null,
          itemId: null,
        },
        { replace: true },
      );
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      submitting = false;
    }
  }

  async function submitPreview() {
    if (sourceMode === 'local' && !selectedFile) {
      error = 'Select a library source file first.';
      return;
    }
    if (sourceMode === 'upload') {
      if (uploading) {
        error = 'Wait for the upload to finish.';
        return;
      }
      if (!uploadFile && !uploadRel) {
        error = 'Choose an MKV file to upload.';
        return;
      }
      if (uploadFile && !/\.mkv$/i.test(uploadFile.name)) {
        error = 'Choose an MKV file to upload.';
        return;
      }
      if (sourceName.trim() && !/\.mkv$/i.test(sourceName.trim())) {
        error = 'Source filename must end in .mkv.';
        return;
      }
    }
    if (sourceMode === 'url') {
      if (!/^https?:\/\//.test(url.trim())) {
        error = 'Enter an http(s) URL.';
        return;
      }
      if (sourceName.trim() && !/\.mkv$/i.test(sourceName.trim())) {
        error = 'Source filename must end in .mkv.';
        return;
      }
    }
    if (sourceMode === 'jellyfin') {
      const sourceError = jellyfinSourceError();
      if (sourceError) {
        error = sourceError;
        return;
      }
    }
    if (candidates.length === 0) {
      error = 'Add at least one candidate configuration.';
      return;
    }
    const wasUpload = sourceMode === 'upload';
    submitting = true;
    try {
      if (wasUpload) {
        if (uploading) return;
        if (uploadFile && !uploadRel) {
          const rel = await uploadSelectedFile();
          if (!rel) return;
        }
        if (!uploadRel) return;
      }
      let sourcePayload: {
        source_relpath?: string;
        source_url?: string;
        source_jellyfin_id?: string;
        source_name?: string;
      };
      if (wasUpload) {
        sourcePayload = { source_relpath: uploadRel };
      } else if (sourceMode === 'url') {
        sourcePayload = {
          source_url: url.trim(),
          source_name: sourceName.trim() || undefined,
        };
      } else if (sourceMode === 'jellyfin') {
        sourcePayload = {
          source_jellyfin_id: selectedJellyfin?.id ?? '',
          source_name: sourceName.trim() || undefined,
        };
      } else {
        sourcePayload = { source_relpath: selectedFile ?? '' };
      }
      const session = (await api.createPreviewSession({
        ...sourcePayload,
        timestamp: Number(timestamp) || 0,
        duration: Number(duration) || 5,
        candidates: payloadCandidates(),
      })) as PreviewSession;
      pendingPreviewSession.set(session.id);
      navigate(
        {
          view: 'media',
          mediaTab: 'review',
          previewSession: session.id,
          previewNew: false,
          previewSource: null,
          newJob: false,
          jobSource: null,
          compare: null,
          itemId: null,
        },
        { replace: true },
      );
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      submitting = false;
    }
  }
</script>

<Modal
  title="New job"
  description="Pick a source, choose what to run, and start. Source media is never modified."
  closeLabel="Close new job"
  modalClass="modal-wide work-composer-modal"
  canClose={!submitting && !uploading}
  {onClose}
>
  <div class="segmented work-mode" role="group" aria-label="Job type">
    <button
      type="button"
      class:active={mode === 'full'}
      disabled={submitting || uploading}
      onclick={() => setMode('full')}
    >
      Full run
    </button>
    <button
      type="button"
      class:active={mode === 'preview'}
      disabled={submitting || uploading}
      onclick={() => setMode('preview')}
    >
      Preview
    </button>
  </div>

  <section class="modal-section">
    <div class="section-head">
      <h3>Source</h3>
      <div class="segmented" role="group" aria-label="Source type">
        <button
          type="button"
          class:active={sourceMode === 'local'}
          onclick={() => setSourceMode('local')}
        >
          Library
        </button>
        <button
          type="button"
          class:active={sourceMode === 'upload'}
          onclick={() => setSourceMode('upload')}
        >
          Upload
        </button>
        <button
          type="button"
          class:active={sourceMode === 'url'}
          onclick={() => setSourceMode('url')}
        >
          URL
        </button>
        <button
          type="button"
          class:active={sourceMode === 'jellyfin'}
          onclick={() => setSourceMode('jellyfin')}
        >
          Jellyfin
        </button>
      </div>
    </div>

    {#if sourceMode === 'local'}
      <p class="muted small selected-source">
        Selected source: <code>{selectedFile ?? 'none'}</code>
      </p>
      <LibraryPicker
        onSelect={pickFile}
        selectedPath={selectedFile}
        onFileChanged={handleFileChanged}
        initialPath={initialDir}
      />
    {:else if sourceMode === 'upload'}
      <label class="field">
        <span class="option-label">Video file</span>
        <input
          type="file"
          accept=".mkv,video/x-matroska"
          bind:this={fileInput}
          onchange={pickUpload}
          disabled={submitting || uploading}
        />
        <span class="option-help">
          {mode === 'full'
            ? 'Uploaded into uploads/ in the shared library and added like a local MKV source.'
            : 'Stored under uploads/ in the shared library for the preview clip.'}
        </span>
      </label>
      {#if uploadFile}
        <p class="muted small selected-file">
          Selected upload: <code>{uploadFile.name}</code> ({formatBytes(uploadFile.size)})
          {#if uploading}
            · uploading…
          {:else if uploadRel}
            · uploaded as <code>{uploadRel}</code>
          {/if}
        </p>
      {/if}
      <label class="field">
        <span class="option-label">Source filename (optional)</span>
        <input
          type="text"
          placeholder={uploadFile?.name ?? 'original filename.mkv'}
          bind:value={sourceName}
          oninput={handleUploadNameInput}
          disabled={submitting || uploading}
        />
        <span class="option-help">
          Stored as uploads/&lt;name&gt;.mkv. Must end in .mkv; leave blank to keep the
          original filename.
        </span>
      </label>
      {#if mode === 'preview' && uploadFile}
        <div class="actions-row">
          <button
            type="button"
            class="secondary"
            disabled={uploading || submitting || Boolean(uploadRel)}
            onclick={uploadSourceForPreview}
          >
            {uploading ? 'Uploading…' : uploadRel ? 'Uploaded' : 'Upload source'}
          </button>
        </div>
      {/if}
    {:else if sourceMode === 'url'}
      <label class="field">
        <span class="option-label">Video URL</span>
        <input
          type="url"
          placeholder="https://example.com/video or a yt-dlp supported page"
          bind:value={url}
          oninput={handleUrlInput}
          disabled={submitting || uploading}
        />
        <span class="option-help">
          Downloaded immediately into downloads/ in the shared library. Downloads are not
          limited by time windows.
        </span>
      </label>
      <label class="field">
        <span class="option-label">Source filename (optional)</span>
        <input
          type="text"
          placeholder="&lt;name from URL&gt;.mkv"
          bind:value={sourceName}
          disabled={submitting || uploading}
        />
        <span class="option-help">
          Stored as downloads/&lt;name&gt;.mkv. Must end in .mkv; leave blank to derive it from
          the URL.
        </span>
      </label>
    {:else}
      {#if !state.jellyfin.configured}
        <div class="inline-notice">
          <p class="muted small">
            Connect your Jellyfin server in Setup → Schedule &amp; Workers to browse its
            libraries.
          </p>
          <button
            type="button"
            class="secondary small"
            disabled={submitting || uploading}
            onclick={() => {
              onClose();
              navigate({
                view: 'setup',
                setupTab: 'settings',
                newJob: false,
                previewNew: false,
                jobSource: null,
                previewSource: null,
                compare: null,
                itemId: null,
              });
            }}
          >
            Open Schedule &amp; Workers
          </button>
        </div>
      {:else}
        {#if jellyfinLoading}
          <p class="muted small">Loading selected Jellyfin item…</p>
        {:else if selectedJellyfin}
          <p class="muted small selected-source">
            Selected source: <code>{selectedJellyfin.label}</code> · <code>{selectedJellyfin.filename}</code>
          </p>
          {#if !selectedJellyfin.mkv}
            <p class="error small">Only MKV Jellyfin items can be processed.</p>
          {/if}
        {:else}
          <p class="muted small selected-source">No Jellyfin item selected.</p>
        {/if}
        <JellyfinPicker
          selected={selectedJellyfin}
          initialLibraryId={jellyfinLibraryId}
          disabled={submitting || uploading}
          onSelect={handleJellyfinSelect}
          onLibraryChange={handleJellyfinLibraryChange}
        />
        <label class="field">
          <span class="option-label">Source filename (optional)</span>
          <input
            type="text"
            placeholder={selectedJellyfin?.filename ?? 'original Jellyfin filename.mkv'}
            bind:value={sourceName}
            disabled={submitting || uploading}
          />
          <span class="option-help">
            Downloaded into jellyfin/&lt;name&gt;.mkv in the shared library. Must end in .mkv;
            leave blank to keep the Jellyfin filename.
          </span>
        </label>
        {#if mode === 'full' && selectedJellyfin?.mkv}
          <label class="checkbox-field">
            <input
              type="checkbox"
              bind:checked={jellyfinRenameOriginal}
              disabled={submitting || uploading}
            />
            <span>
              <strong>Keep the Jellyfin original as <code>{jellyfinOriginalPreview}</code></strong>
              <span class="option-help">
                Delivery renames the existing Jellyfin file to this name and stores the enhanced
                version beside it as <code>{jellyfinStemPreview || '<movie>'} - Enhanced ({selectedPipeline?.technical_name ?? '<technical name>'}).mkv</code>,
                preserving the Jellyfin item metadata and versions.
              </span>
            </span>
          </label>
        {:else if sourceMode === 'jellyfin' && mode === 'preview'}
          <p class="muted small">Previews never rename or deliver files back to Jellyfin.</p>
        {/if}
      {/if}
    {/if}
  </section>

  {#if mode === 'full'}
    <section class="modal-section">
      <div class="section-head">
        <h3>Pipeline and queue</h3>
      </div>
      <div class="form-grid">
        <label class="field">
          <span class="option-label">Pipeline</span>
          <select bind:value={pipelineId} disabled={submitting}>
            {#each state.pipelines as pipeline}
              <option value={pipeline.id}>{pipelineLabel(pipeline)}</option>
            {/each}
          </select>
          {#if selectedPipeline}
            <span class="option-help">
              {selectedPipeline.stages.map((stage) => stage.worker).join(' → ')} · output folder
              <code>{selectedPipeline.slug}/outputs/</code> · suffix
              <code> - Enhanced ({selectedPipeline.technical_name}).mkv</code>
            </span>
          {/if}
        </label>
        <label class="field">
          <span class="option-label">Queue</span>
          <select bind:value={queue} disabled={submitting}>
            <option value="normal">Normal</option>
            <option value="priority">Priority</option>
          </select>
          <span class="option-help">
            Priority jobs preempt normal jobs at the next checkpoint.
          </span>
        </label>
        <label class="field">
          <span class="option-label">Output filename (optional)</span>
          <input
            type="text"
            placeholder="default from source name"
            bind:value={outputName}
            disabled={submitting}
          />
          <span class="option-help">
            Replaces the default <code> - Enhanced (technical name)</code> suffix. Must end in
            .mkv and stay inside the pipeline's outputs folder.
          </span>
        </label>
      </div>

      {#if predictedOutput}
        <div class="output-preview">
          <span class="output-label">Predicted output</span>
          <code>{predictedOutput}</code>
          <span class="muted small">
            A numeric suffix is added automatically if that name is already taken.
          </span>
        </div>
      {/if}
      {#if state.pipelines.length === 0}
        <p class="warning">
          No pipelines exist yet. Create one in Setup → Pipelines first.
        </p>
      {/if}
    </section>
  {:else}
    <section class="modal-section">
      <div class="section-head">
        <h3>Clip range</h3>
        <span class="muted small">Start and duration within the source video</span>
      </div>
      {#if previewSourceRel}
        <SourceRangePicker
          sourceRel={previewSourceRel}
          bind:timestamp
          bind:duration
          disabled={submitting || uploading}
        />
      {:else}
        <div class="form-grid">
          <label class="field">
            <span class="option-label">Start timestamp (seconds)</span>
            <input
              type="number"
              min="0"
              step="0.1"
              bind:value={timestamp}
              disabled={submitting || uploading}
            />
          </label>
          <label class="field">
            <span class="option-label">Clip duration (seconds, max 30)</span>
            <input
              type="number"
              min="0.1"
              max="30"
              step="0.1"
              bind:value={duration}
              disabled={submitting || uploading}
            />
          </label>
        </div>
        {#if sourceMode === 'url'}
          <p class="muted small">
            The URL downloads first; the clip range is applied after the download completes.
          </p>
        {:else if sourceMode === 'jellyfin'}
          <p class="muted small">
            The Jellyfin item downloads first; the clip range is applied after the download
            completes.
          </p>
        {/if}
      {/if}
    </section>

    <section class="modal-section">
      <div class="section-head">
        <h3>Candidates</h3>
        <span class="muted small">{candidates.length} configured</span>
      </div>
      {#each candidates as candidate, index (candidate.key)}
        <CandidateEditor
          {candidate}
          {state}
          {index}
          disabled={submitting}
          onRemove={() => removeCandidate(index)}
        />
      {/each}
      <div class="actions-row composer-add-row">
        <button
          type="button"
          class="secondary"
          disabled={submitting}
          onclick={() => addCandidate('template')}
        >
          + Pipeline candidate
        </button>
        <button
          type="button"
          class="secondary"
          disabled={submitting}
          onclick={() => addCandidate('custom')}
        >
          + Custom candidate
        </button>
      </div>
    </section>
  {/if}

  <svelte:fragment slot="footer">
    {#if error}
      <span class="foot-note foot-error" role="alert">{error}</span>
    {:else if message}
      <span class="foot-note foot-success" role="status">{message}</span>
    {:else if mode === 'full' && !hasSource}
      <span class="foot-note">
        {sourceMode === 'local'
          ? 'Select a file above to continue.'
          : 'Enter a source above to continue.'}
      </span>
    {:else if mode === 'preview'}
      <span class="foot-note">
        Candidates render one after another; the clip is prepared first.
      </span>
    {/if}
    <button type="button" class="secondary" disabled={submitting || uploading} onclick={onClose}>
      Close
    </button>
    <button
      type="button"
      class="primary"
      disabled={submitting ||
        uploading ||
        (mode === 'full' && (state.pipelines.length === 0 || !hasSource))}
      onclick={submit}
    >
      {submitting
        ? mode === 'full'
          ? sourceMode === 'upload'
            ? 'Uploading…'
            : 'Starting…'
          : 'Creating…'
        : mode === 'full'
          ? 'Start full run'
          : 'Create preview session'}
    </button>
  </svelte:fragment>
</Modal>

<style>
  .work-mode {
    margin: 0;
  }

  .selected-source {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    margin: 0;
    padding: 0.45rem 0.6rem;
    background: var(--surface-inset);
    border: 1px solid var(--border-soft);
    border-radius: var(--radius-sm);
    overflow: hidden;
  }

  .selected-source code {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .selected-file {
    margin: 0;
  }

  .inline-notice {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.5rem 0.75rem;
    padding: 0.55rem 0.65rem;
    background: var(--surface-inset);
    border: 1px solid var(--border-soft);
    border-radius: var(--radius-sm);
  }

  .inline-notice p {
    margin: 0;
    flex: 1 1 200px;
  }

  .output-preview {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.35rem 0.55rem;
    margin: 0;
    padding: 0.55rem 0.65rem;
    background: var(--surface-inset);
    border: 1px solid var(--border-soft);
    border-radius: var(--radius-sm);
  }

  .output-label {
    font-size: 0.72rem;
    font-weight: 650;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--text-muted);
  }

  .composer-add-row {
    margin-top: 0;
  }
</style>
