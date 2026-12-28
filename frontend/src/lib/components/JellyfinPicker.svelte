<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { api } from '../api';
  import { formatBytes, formatDuration } from '../format';
  import type { JellyfinItem, JellyfinLibrary } from '../types';

  export let selected: JellyfinItem | null = null;
  export let disabled = false;
  export let initialLibraryId = '';
  export let onSelect: (item: JellyfinItem) => void;
  export let onLibraryChange:
    | ((libraryId: string, userInitiated?: boolean) => void)
    | null = null;

  let libraries: JellyfinLibrary[] = [];
  let libraryId = '';
  let search = '';
  let items: JellyfinItem[] = [];
  let total = 0;
  let loadingLibraries = false;
  let loading = false;
  let librariesError = '';
  let error = '';
  let started = false;
  let itemToken = 0;
  let libraryToken = 0;
  let searchTimer: ReturnType<typeof setTimeout> | undefined;
  let lastInitialLibraryId = initialLibraryId;
  let loadedSearch = '';
  let loadedLibraryId = '';

  $: if (started && initialLibraryId !== lastInitialLibraryId) {
    lastInitialLibraryId = initialLibraryId;
    if (
      initialLibraryId &&
      initialLibraryId !== libraryId &&
      libraries.some((library) => library.id === initialLibraryId)
    ) {
      libraryId = initialLibraryId;
      void loadItems(true);
    }
  }

  onMount(() => {
    started = true;
    lastInitialLibraryId = initialLibraryId;
    void loadLibraries();
  });

  onDestroy(() => {
    started = false;
    libraryToken += 1;
    itemToken += 1;
    if (searchTimer) clearTimeout(searchTimer);
  });

  async function loadLibraries() {
    const token = ++libraryToken;
    loadingLibraries = true;
    librariesError = '';
    try {
      const result = await api.jellyfinLibraries();
      if (token !== libraryToken) return;
      libraries = result;
      let nextLibrary = '';
      if (initialLibraryId && result.some((library) => library.id === initialLibraryId)) {
        nextLibrary = initialLibraryId;
      } else if (libraryId && result.some((library) => library.id === libraryId)) {
        nextLibrary = libraryId;
      } else {
        nextLibrary = result[0]?.id ?? '';
      }
      if (nextLibrary !== libraryId) {
        libraryId = nextLibrary;
        onLibraryChange?.(libraryId, false);
      }
      await loadItems(true);
    } catch (exc) {
      if (token !== libraryToken) return;
      librariesError = exc instanceof Error ? exc.message : String(exc);
    } finally {
      if (token === libraryToken) loadingLibraries = false;
    }
  }

  async function loadItems(reset: boolean) {
    if (searchTimer) {
      clearTimeout(searchTimer);
      searchTimer = undefined;
    }
    if (!libraryId) {
      itemToken += 1;
      items = [];
      total = 0;
      error = '';
      loading = false;
      loadedSearch = '';
      loadedLibraryId = '';
      return;
    }
    const token = ++itemToken;
    const requestLibrary = libraryId;
    const requestSearch = search.trim();
    const nextStart = reset ? 0 : items.length;
    loading = true;
    error = '';
    loadedSearch = requestSearch;
    loadedLibraryId = requestLibrary;
    try {
      const page = await api.jellyfinItems(requestLibrary, requestSearch, nextStart, 50);
      if (token !== itemToken) return;
      items = reset ? page.items : [...items, ...page.items];
      total = page.total;
    } catch (exc) {
      if (token !== itemToken) return;
      error = exc instanceof Error ? exc.message : String(exc);
      if (reset) {
        items = [];
        total = 0;
      }
    } finally {
      if (token === itemToken) loading = false;
    }
  }

  function chooseLibrary(event: Event) {
    libraryId = event.currentTarget instanceof HTMLSelectElement ? event.currentTarget.value : '';
    onLibraryChange?.(libraryId, true);
    void loadItems(true);
  }

  function scheduleSearch() {
    if (searchTimer) clearTimeout(searchTimer);
    itemToken += 1;
    loading = true;
    error = '';
    if (search.trim() !== loadedSearch) {
      items = [];
      total = 0;
    }
    searchTimer = setTimeout(() => {
      void loadItems(true);
    }, 250);
  }

  function loadMore() {
    const reset = search.trim() !== loadedSearch || libraryId !== loadedLibraryId;
    void loadItems(reset);
  }
</script>

<div class="jellyfin-picker">
  <div class="jellyfin-toolbar">
    <label class="field jellyfin-library-field">
      <span class="option-label">Jellyfin library</span>
      <select
        value={libraryId}
        onchange={chooseLibrary}
        disabled={disabled || loadingLibraries || libraries.length === 0}
      >
        {#each libraries as library (library.id)}
          <option value={library.id}>{library.name}</option>
        {/each}
      </select>
    </label>
    <label class="field jellyfin-search-field">
      <span class="option-label">Search items</span>
      <input
        type="search"
        placeholder="Movie, show or episode…"
        bind:value={search}
        oninput={scheduleSearch}
        disabled={disabled || loadingLibraries || !libraryId}
      />
    </label>
    <button
      type="button"
      class="secondary small jellyfin-refresh"
      disabled={disabled || loadingLibraries || loading}
      onclick={() => void loadLibraries()}
    >
      {loadingLibraries ? 'Loading…' : 'Refresh'}
    </button>
  </div>
  <p class="muted small jellyfin-hint">Only MKV Jellyfin items can be used as sources.</p>

  {#if librariesError}<p class="error">{librariesError}</p>{/if}
  {#if error}<p class="error">{error}</p>{/if}
  {#if started && !loadingLibraries && libraries.length === 0 && !librariesError}
    <p class="muted small">No Jellyfin libraries are visible to this API key.</p>
  {/if}
  {#if loading && items.length === 0}
    <p class="muted small">Loading Jellyfin items…</p>
  {/if}

  {#if items.length > 0}
    <div class="jellyfin-list">
      {#each items as entry (entry.id)}
        <button
          type="button"
          class="jellyfin-entry"
          class:selected={selected?.id === entry.id}
          aria-pressed={selected?.id === entry.id}
          disabled={disabled || !entry.mkv}
          title={entry.mkv
            ? entry.filename || entry.label
            : `${entry.filename || entry.name} — only MKV sources are supported`}
          onclick={() => onSelect(entry)}
        >
          <span class="jellyfin-entry-main">
            <strong class="truncate">{entry.label}</strong>
            <span class="muted small truncate">{entry.filename || 'No file path returned'}</span>
          </span>
          <span class="jellyfin-entry-meta">
            {#if !entry.mkv}<span class="badge status-failed">MKV only</span>{/if}
            {#if entry.runtime_seconds !== null}
              <span class="muted small">{formatDuration(entry.runtime_seconds)}</span>
            {/if}
            {#if entry.size !== null}
              <span class="muted small">{formatBytes(entry.size)}</span>
            {/if}
          </span>
        </button>
      {/each}
    </div>
  {/if}

  {#if items.length === 0 && !loading && !error && libraryId && started}
    <p class="muted small">No Jellyfin video items match this view.</p>
  {/if}

  {#if items.length < total}
    <button
      type="button"
      class="secondary small jellyfin-more"
      disabled={disabled || loading}
      onclick={loadMore}
    >
      {loading ? 'Loading…' : `Load more (${items.length} of ${total})`}
    </button>
  {/if}
</div>

<style>
  .jellyfin-picker {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
    min-width: 0;
  }

  .jellyfin-toolbar {
    display: flex;
    flex-wrap: wrap;
    align-items: end;
    gap: 0.5rem 0.6rem;
  }

  .jellyfin-library-field {
    flex: 1 1 160px;
    min-width: 0;
  }

  .jellyfin-search-field {
    flex: 2 1 220px;
    min-width: 0;
  }

  .jellyfin-refresh {
    flex: 0 0 auto;
    margin-bottom: 0.2rem;
  }

  .jellyfin-hint {
    margin: 0;
  }

  .jellyfin-list {
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
    max-height: 300px;
    overflow-y: auto;
    padding-right: 0.15rem;
  }

  .jellyfin-entry {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.6rem;
    width: 100%;
    min-height: 42px;
    padding: 0.45rem 0.55rem;
    text-align: left;
    background: var(--surface-inset);
    border: 1px solid var(--border-soft);
    border-radius: var(--radius-sm);
    color: var(--text);
  }

  .jellyfin-entry:hover:not(:disabled) {
    border-color: var(--accent);
    background: #17222f;
  }

  .jellyfin-entry.selected {
    border-color: var(--accent);
    background: rgba(105, 167, 255, 0.12);
  }

  .jellyfin-entry:disabled {
    opacity: 0.55;
    cursor: not-allowed;
  }

  .jellyfin-entry-main {
    display: flex;
    flex-direction: column;
    gap: 0.08rem;
    min-width: 0;
    flex: 1 1 auto;
  }

  .jellyfin-entry-main strong {
    font-size: 0.86rem;
  }

  .jellyfin-entry-meta {
    display: flex;
    flex-wrap: wrap;
    justify-content: flex-end;
    align-items: center;
    gap: 0.25rem 0.4rem;
    flex: 0 0 auto;
  }

  .jellyfin-more {
    align-self: flex-start;
  }

  @media (max-width: 640px) {
    .jellyfin-entry {
      align-items: flex-start;
    }

    .jellyfin-entry-meta {
      max-width: 42%;
    }

    .jellyfin-list {
      max-height: 260px;
    }
  }
</style>
