<script lang="ts">
  import { api } from '../lib/api';
  import { buildCompareOptions } from '../lib/compare';
  import LibraryPicker from '../lib/components/LibraryPicker.svelte';
  import { basename, formatBytes } from '../lib/format';
  import { navigate, route } from '../lib/router';
  import { openCompare } from '../lib/stores';
  import type { AppState, LibraryEntry, LibraryListing } from '../lib/types';

  export let state: AppState;

  let uploadInput: HTMLInputElement;
  let uploading = false;
  let error = '';
  let notice = '';
  let refreshKey = 0;
  let listing: LibraryListing | null = null;

  $: selected = $route.libraryFile;
  $: selectedEntry =
    selected && listing
      ? (listing.entries.find((entry) => entry.relpath === selected && entry.type === 'file') ??
        null)
      : null;
  $: compareEntries = selected
    ? buildCompareOptions(state).filter((entry) => entry.relpath !== selected)
    : [];

  function selectFile(entry: LibraryEntry) {
    error = '';
    notice = '';
    navigate({ libraryFile: entry.relpath }, { replace: true });
  }

  function handleFileChanged(oldRel: string, newRel: string | null) {
    if ($route.libraryFile !== oldRel) return;
    navigate({ libraryFile: newRel }, { replace: true });
    if (!newRel) error = 'The selected source file was deleted.';
  }

  function handlePathChange(path: string) {
    if ($route.libraryPath === path) return;
    navigate({ libraryPath: path, libraryFile: null }, { replace: true });
  }

  function startFullRun() {
    navigate({
      newJob: true,
      previewNew: false,
      jobSource: $route.libraryFile ?? null,
      previewSource: null,
    });
  }

  function previewClip() {
    if (!selected) return;
    navigate({
      view: 'media',
      mediaTab: 'review',
      previewNew: true,
      newJob: false,
      previewSource: selected,
      jobSource: null,
      compare: null,
      itemId: null,
    });
  }

  function compareSelected() {
    if (!selected || compareEntries.length === 0) return;
    const right = compareEntries[0];
    openCompare({
      left: selected,
      right: right.relpath,
      leftLabel: `Library: ${basename(selected)}`,
      rightLabel: right.label,
      leftOffset: 0,
      rightOffset: right.offset,
    });
  }

  async function handleUpload(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    const file = input.files?.[0] ?? null;
    if (!file) return;
    error = '';
    notice = '';
    if (!/\.mkv$/i.test(file.name)) {
      error = 'Choose an MKV file to upload.';
      input.value = '';
      return;
    }
    uploading = true;
    try {
      const uploaded = await api.uploadLibraryFile(file);
      const slash = uploaded.relpath.lastIndexOf('/');
      const folder = slash === -1 ? '' : uploaded.relpath.slice(0, slash);
      navigate({ libraryPath: folder, libraryFile: uploaded.relpath }, { replace: true });
      refreshKey += 1;
      notice = `Uploaded ${uploaded.relpath}.`;
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      uploading = false;
      input.value = '';
    }
  }
</script>

<div class="library-view">
  {#if error}<p class="error">{error}</p>{/if}
  {#if notice}<p class="success">{notice}</p>{/if}

  <div class={`library-layout ${selected ? '' : 'no-selection'}`}>
    <section class="panel library-browser-panel">
      <div class="panel-head library-browser-head">
        <div>
          <h3>Files</h3>
          <p class="section-help">Select an MKV to act on it.</p>
        </div>
        <div class="library-browser-actions">
          <input
            type="file"
            accept=".mkv,video/x-matroska"
            class="library-upload-input"
            aria-label="Upload file to library"
            bind:this={uploadInput}
            onchange={handleUpload}
          />
          <button
            type="button"
            class="secondary small"
            disabled={uploading}
            onclick={() => uploadInput?.click()}
          >
            {uploading ? 'Uploading…' : 'Upload file'}
          </button>
        </div>
      </div>
      <LibraryPicker
        onSelect={selectFile}
        selectedPath={selected}
        onFileChanged={handleFileChanged}
        initialPath={$route.libraryPath}
        onPathChange={handlePathChange}
        onListing={(nextListing) => (listing = nextListing)}
        {refreshKey}
      />
    </section>

    {#if selected}
      <section class="panel library-detail-panel">
        <div class="panel-head library-detail-head">
          <div class="library-detail-title">
            <span class="detail-label">Selected file</span>
            <h2 class="truncate">{basename(selected)}</h2>
          </div>
        </div>
        <div class="library-file-meta">
          <code class="truncate" title={selected}>{selected}</code>
          {#if selectedEntry && selectedEntry.size !== undefined}
            <span class="muted small">{formatBytes(selectedEntry.size)}</span>
          {/if}
        </div>

        <div class="actions-row library-main-actions">
          <button type="button" class="primary" onclick={startFullRun}>Start full run</button>
          <button type="button" class="secondary" onclick={previewClip}>Preview clip</button>
          <button
            type="button"
            class="secondary"
            disabled={compareEntries.length === 0}
            title={compareEntries.length === 0
              ? 'No other videos are available yet'
              : `Compare with ${compareEntries[0].label}`}
            onclick={compareSelected}
          >
            Compare…
          </button>
        </div>
        {#if compareEntries.length === 0}
          <p class="muted small">
            Compare becomes available once another library, history or preview video exists.
          </p>
        {/if}
      </section>
    {/if}
  </div>
</div>

<style>
  .library-view {
    display: flex;
    flex-direction: column;
    gap: 0.85rem;
  }

  .library-upload-input {
    position: absolute;
    width: 1px;
    height: 1px;
    padding: 0;
    margin: -1px;
    overflow: hidden;
    clip: rect(0, 0, 0, 0);
    white-space: nowrap;
    border: 0;
  }

  .library-browser-head {
    align-items: flex-start;
    flex-wrap: wrap;
    gap: 0.55rem 0.85rem;
  }

  .library-browser-actions {
    display: flex;
    align-items: center;
    gap: 0.45rem;
  }

  .library-layout {
    display: grid;
    grid-template-columns: minmax(0, 1.15fr) minmax(280px, 0.85fr);
    gap: 1.15rem;
    align-items: start;
  }

  .library-layout.no-selection {
    grid-template-columns: minmax(0, 1fr);
  }

  .library-detail-title {
    min-width: 0;
  }

  .library-detail-title h2 {
    margin: 0;
    font-size: 1.15rem;
  }

  .library-file-meta {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.35rem 0.65rem;
    padding: 0.5rem 0.6rem;
    background: #11161d;
    border: 1px solid var(--border-soft);
    border-radius: var(--radius-sm);
    min-width: 0;
  }

  .library-file-meta code {
    flex: 1 1 200px;
    background: transparent;
    padding: 0;
    overflow-wrap: anywhere;
  }

  .library-main-actions {
    margin-top: 0;
  }

  @media (max-width: 900px) {
    .library-layout {
      grid-template-columns: minmax(0, 1fr);
    }
  }
</style>
