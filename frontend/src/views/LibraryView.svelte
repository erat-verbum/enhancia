<script lang="ts">
  import { api } from '../lib/api';
  import { buildCompareOptions } from '../lib/compare';
  import JellyfinPicker from '../lib/components/JellyfinPicker.svelte';
  import LibraryPicker from '../lib/components/LibraryPicker.svelte';
  import { basename, formatBytes } from '../lib/format';
  import { jellyfinSource, navigate, route } from '../lib/router';
  import { openCompare } from '../lib/stores';
  import type {
    AppState,
    JellyfinItem,
    LibraryEntry,
    LibraryListing,
  } from '../lib/types';

  export let state: AppState;

  let uploadInput: HTMLInputElement;
  let uploadName = '';
  let uploading = false;
  let error = '';
  let notice = '';
  let refreshKey = 0;
  let listing: LibraryListing | null = null;
  let selectedJellyfin: JellyfinItem | null = null;
  let jellyfinLoading = false;
  let jellyfinError = '';
  let jellyfinLoadToken = 0;
  let loadedJellyfinId: string | null = null;

  $: jellyfinMode = $route.librarySource === 'jellyfin';
  $: jellyfinConfigured = state.jellyfin.configured;
  $: selected = $route.libraryFile;
  $: if (!jellyfinMode) {
    resetJellyfinSelection();
  }
  $: if (jellyfinMode && !jellyfinConfigured) {
    resetJellyfinSelection();
  }
  $: if (jellyfinMode && jellyfinConfigured && $route.jellyfinItem !== loadedJellyfinId) {
    const itemId = $route.jellyfinItem;
    loadedJellyfinId = itemId;
    cancelJellyfinLoad();
    selectedJellyfin = null;
    jellyfinError = '';
    if (itemId) void loadJellyfinItem(itemId);
  }
  $: selectedSource = jellyfinMode
    ? jellyfinConfigured && selectedJellyfin?.mkv
      ? jellyfinSource(selectedJellyfin.id)
      : null
    : selected;
  $: selectedEntry =
    selected && listing
      ? (listing.entries.find((entry) => entry.relpath === selected && entry.type === 'file') ??
        null)
      : null;
  $: compareEntries = selected
    ? buildCompareOptions(state).filter((entry) => entry.relpath !== selected)
    : [];

  function cancelJellyfinLoad() {
    jellyfinLoadToken += 1;
    jellyfinLoading = false;
  }

  function resetJellyfinSelection() {
    if (
      loadedJellyfinId === null &&
      selectedJellyfin === null &&
      jellyfinError === '' &&
      !jellyfinLoading
    ) {
      return;
    }
    cancelJellyfinLoad();
    loadedJellyfinId = null;
    selectedJellyfin = null;
    jellyfinError = '';
  }

  async function loadJellyfinItem(id: string) {
    const token = ++jellyfinLoadToken;
    jellyfinLoading = true;
    jellyfinError = '';
    selectedJellyfin = null;
    try {
      const item = await api.jellyfinItem(id);
      if (token !== jellyfinLoadToken) return;
      selectedJellyfin = item;
    } catch (exc) {
      if (token !== jellyfinLoadToken) return;
      selectedJellyfin = null;
      jellyfinError = exc instanceof Error ? exc.message : String(exc);
    } finally {
      if (token === jellyfinLoadToken) jellyfinLoading = false;
    }
  }

  function setLibrarySource(next: 'local' | 'jellyfin') {
    error = '';
    notice = '';
    if ($route.librarySource === next) return;
    navigate({ librarySource: next }, { replace: true });
  }

  function handleJellyfinSelect(item: JellyfinItem) {
    error = '';
    notice = '';
    jellyfinError = '';
    cancelJellyfinLoad();
    selectedJellyfin = item;
    loadedJellyfinId = item.id;
    navigate({ jellyfinItem: item.id }, { replace: true });
  }

  function handleJellyfinLibraryChange(libraryId: string, userInitiated = false) {
    if (userInitiated) {
      cancelJellyfinLoad();
      selectedJellyfin = null;
      loadedJellyfinId = null;
      jellyfinError = '';
      navigate({ jellyfinLibrary: libraryId, jellyfinItem: null }, { replace: true });
      return;
    }
    if ($route.jellyfinLibrary === libraryId) return;
    navigate({ jellyfinLibrary: libraryId }, { replace: true });
  }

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
    const source = selectedSource;
    if (!source) return;
    navigate({
      newJob: true,
      previewNew: false,
      jobSource: source,
      previewSource: null,
    });
  }

  function previewClip() {
    const source = selectedSource;
    if (!source) return;
    navigate({
      view: 'media',
      mediaTab: 'review',
      previewNew: true,
      newJob: false,
      previewSource: source,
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
    const chosenName = uploadName.trim();
    if (chosenName && !/\.mkv$/i.test(chosenName)) {
      error = 'Source filename must end in .mkv.';
      input.value = '';
      return;
    }
    uploading = true;
    try {
      const uploaded = await api.uploadLibraryFile(file, chosenName || undefined);
      const slash = uploaded.relpath.lastIndexOf('/');
      const folder = slash === -1 ? '' : uploaded.relpath.slice(0, slash);
      navigate({ libraryPath: folder, libraryFile: uploaded.relpath }, { replace: true });
      uploadName = '';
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
  {#if error || jellyfinError}<p class="error">{error || jellyfinError}</p>{/if}
  {#if notice}<p class="success">{notice}</p>{/if}

  <div
    class={`library-layout ${
      jellyfinMode
        ? jellyfinConfigured && selectedJellyfin
          ? ''
          : 'no-selection'
        : selected
          ? ''
          : 'no-selection'
    }`}
  >
    <section class="panel library-browser-panel">
      <div class="panel-head library-browser-head">
        <div>
          <h3>Files</h3>
          <p class="section-help">
            {jellyfinMode
              ? 'Browse Jellyfin libraries and choose an MKV source.'
              : 'Select an MKV to act on it.'}
          </p>
        </div>
        <div class="library-browser-controls">
          <div class="segmented library-source-switch" role="group" aria-label="Library source">
            <button
              type="button"
              class:active={!jellyfinMode}
              aria-pressed={!jellyfinMode}
              onclick={() => setLibrarySource('local')}
            >
              Library
            </button>
            <button
              type="button"
              class:active={jellyfinMode}
              aria-pressed={jellyfinMode}
              disabled={!state.jellyfin.configured}
              title={!state.jellyfin.configured
                ? 'Configure Jellyfin in Setup → Schedule & Workers first'
                : 'Browse Jellyfin libraries'}
              onclick={() => setLibrarySource('jellyfin')}
            >
              Jellyfin
            </button>
          </div>
          {#if !jellyfinMode}
            <div class="library-browser-actions">
              <input
                type="file"
                accept=".mkv,video/x-matroska"
                class="library-upload-input"
                aria-label="Upload file to library"
                bind:this={uploadInput}
                onchange={handleUpload}
              />
              <input
                type="text"
                class="library-upload-name"
                placeholder="Stored filename (optional).mkv"
                aria-label="Upload filename (optional)"
                bind:value={uploadName}
                disabled={uploading}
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
          {/if}
        </div>
      </div>
      {#if jellyfinMode}
        {#if !state.jellyfin.configured}
          <div class="empty-state compact">
            <strong>Jellyfin is not connected</strong>
            <p>Add your Jellyfin URL and API key in Setup → Schedule &amp; Workers.</p>
            <button
              type="button"
              class="primary small"
              onclick={() =>
                navigate({
                  view: 'setup',
                  setupTab: 'settings',
                  compare: null,
                  itemId: null,
                })}
            >
              Open Schedule &amp; Workers
            </button>
          </div>
        {:else}
          <JellyfinPicker
            selected={selectedJellyfin}
            initialLibraryId={$route.jellyfinLibrary}
            onSelect={handleJellyfinSelect}
            onLibraryChange={handleJellyfinLibraryChange}
          />
          {#if jellyfinLoading}
            <p class="muted small">Loading selected Jellyfin item…</p>
          {/if}
        {/if}
      {:else}
        <LibraryPicker
          onSelect={selectFile}
          selectedPath={selected}
          onFileChanged={handleFileChanged}
          initialPath={$route.libraryPath}
          onPathChange={handlePathChange}
          onListing={(nextListing) => (listing = nextListing)}
          {refreshKey}
        />
      {/if}
    </section>

    {#if jellyfinMode && jellyfinConfigured && selectedJellyfin}
      <section class="panel library-detail-panel">
        <div class="panel-head library-detail-head">
          <div class="library-detail-title">
            <span class="detail-label">Selected Jellyfin source</span>
            <h2 class="truncate">{selectedJellyfin.label}</h2>
          </div>
        </div>
        <div class="library-file-meta">
          <code class="truncate" title={selectedJellyfin.filename}>{selectedJellyfin.filename}</code>
          {#if selectedJellyfin.size !== null}
            <span class="muted small">{formatBytes(selectedJellyfin.size)}</span>
          {/if}
        </div>
        {#if !selectedJellyfin.mkv}
          <p class="error small">Only MKV Jellyfin items can be processed.</p>
        {/if}
        <div class="actions-row library-main-actions">
          <button
            type="button"
            class="primary"
            disabled={!selectedJellyfin.mkv}
            onclick={startFullRun}
          >
            Start full run
          </button>
          <button
            type="button"
            class="secondary"
            disabled={!selectedJellyfin.mkv}
            onclick={previewClip}
          >
            Preview
          </button>
        </div>
        <p class="muted small">
          Sources download from Jellyfin into <code>jellyfin/</code> in the shared library. Full
          runs deliver the result beside the original Jellyfin file as a new version.
        </p>
      </section>
    {:else if !jellyfinMode && selected}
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
          <button type="button" class="secondary" onclick={previewClip}>Preview</button>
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
            Compare becomes available once another library, full-run or preview video exists.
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

  .library-browser-controls {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.45rem 0.6rem;
  }

  .library-source-switch {
    margin: 0;
  }

  .library-browser-actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.45rem;
  }

  .library-upload-name {
    width: 13rem;
    max-width: 100%;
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
