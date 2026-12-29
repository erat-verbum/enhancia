<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { api } from '../api';
  import { formatBytes, formatDuration } from '../format';
  import type {
    JellyfinItem,
    JellyfinItemType,
    JellyfinLibrary,
    JellyfinSort,
  } from '../types';

  const PAGE_SIZE = 50;
  const ROW_HEIGHT = 58;
  const OVERSCAN = 4;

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
  let itemType: JellyfinItemType = 'all';
  let sort: JellyfinSort = 'name';
  let items: JellyfinItem[] = [];
  let total: number | null = 0;
  let hasMore = false;
  let loadingLibraries = false;
  let loading = false;
  let loadingReset = false;
  let loadingMore = false;
  let librariesError = '';
  let error = '';
  let started = false;
  let itemToken = 0;
  let libraryToken = 0;
  let searchTimer: ReturnType<typeof setTimeout> | undefined;
  let lastInitialLibraryId = initialLibraryId;
  let loadedSearch = '';
  let loadedLibraryId = '';
  let loadedItemType: JellyfinItemType = 'all';
  let loadedSort: JellyfinSort = 'name';
  let itemAbort: AbortController | undefined;
  let libraryAbort: AbortController | undefined;
  let listEl: HTMLDivElement;
  let scrollTop = 0;
  let viewportHeight = 300;

  $: visibleStart = Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - OVERSCAN);
  $: visibleEnd = Math.min(
    items.length,
    Math.ceil((scrollTop + viewportHeight) / ROW_HEIGHT) + OVERSCAN,
  );
  $: visibleItems = items.slice(visibleStart, visibleEnd);
  $: if (listEl && listEl.clientHeight !== viewportHeight) {
    viewportHeight = listEl.clientHeight;
  }
  $: summaryText = summaryLabel(items.length, total);

  function summaryLabel(loaded: number, count: number | null): string {
    if (loaded === 0) return '';
    if (count === null) return `Loaded ${loaded} item${loaded === 1 ? '' : 's'}`;
    if (loaded < count) return `Loaded ${loaded} of ${count} items`;
    return `${count} item${count === 1 ? '' : 's'}`;
  }

  function isAbortError(exc: unknown): boolean {
    return (
      typeof exc === 'object' &&
      exc !== null &&
      'name' in exc &&
      (exc as { name?: string }).name === 'AbortError'
    );
  }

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
    abortItemsRequest();
    if (libraryAbort) {
      libraryAbort.abort();
      libraryAbort = undefined;
    }
  });

  function abortItemsRequest() {
    if (itemAbort) {
      itemAbort.abort();
      itemAbort = undefined;
    }
  }

  function resetScroll() {
    scrollTop = 0;
    if (listEl) listEl.scrollTop = 0;
  }

  function resetList() {
    items = [];
    total = 0;
    hasMore = false;
    resetScroll();
  }

  async function loadLibraries(refresh = false) {
    const token = ++libraryToken;
    if (libraryAbort) libraryAbort.abort();
    const controller = new AbortController();
    libraryAbort = controller;
    if (refresh) {
      if (searchTimer) {
        clearTimeout(searchTimer);
        searchTimer = undefined;
      }
      abortItemsRequest();
      itemToken += 1;
      loading = false;
      loadingReset = false;
      loadingMore = false;
    }
    loadingLibraries = true;
    librariesError = '';
    try {
      const result = await api.jellyfinLibraries({
        refresh,
        signal: controller.signal,
      });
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
      if (token !== libraryToken || isAbortError(exc)) return;
      librariesError = exc instanceof Error ? exc.message : String(exc);
    } finally {
      if (token === libraryToken) {
        loadingLibraries = false;
        if (libraryAbort === controller) libraryAbort = undefined;
      }
    }
  }

  async function loadItems(reset: boolean) {
    if (searchTimer) {
      clearTimeout(searchTimer);
      searchTimer = undefined;
    }
    abortItemsRequest();
    const token = ++itemToken;
    if (!libraryId) {
      resetScroll();
      items = [];
      total = 0;
      hasMore = false;
      error = '';
      loading = false;
      loadingReset = false;
      loadingMore = false;
      loadedSearch = '';
      loadedLibraryId = '';
      loadedItemType = 'all';
      loadedSort = 'name';
      return;
    }
    const requestLibrary = libraryId;
    const requestSearch = search.trim();
    const requestItemType = itemType;
    const requestSort = sort;
    const nextStart = reset ? 0 : items.length;
    const controller = new AbortController();
    itemAbort = controller;
    loading = true;
    loadingReset = reset;
    loadingMore = !reset;
    error = '';
    try {
      const page = await api.jellyfinItems(requestLibrary, {
        search: requestSearch,
        start: nextStart,
        limit: PAGE_SIZE,
        itemType: requestItemType,
        sort: requestSort,
        withTotal: reset,
        signal: controller.signal,
      });
      if (token !== itemToken) return;
      if (reset) {
        loadedSearch = requestSearch;
        loadedLibraryId = requestLibrary;
        loadedItemType = requestItemType;
        loadedSort = requestSort;
        items = page.items;
        total =
          page.total ??
          (page.items.length < PAGE_SIZE ? page.items.length : null);
        hasMore =
          page.items.length === PAGE_SIZE &&
          (total === null || items.length < total);
        resetScroll();
      } else {
        const knownIds = new Set(items.map((entry) => entry.id));
        const added = page.items.filter((entry) => !knownIds.has(entry.id));
        items = [...items, ...added];
        if (page.items.length < PAGE_SIZE) {
          total = items.length;
          hasMore = false;
        } else if (total !== null && items.length >= total) {
          hasMore = false;
        } else {
          hasMore = page.items.length === PAGE_SIZE;
        }
      }
    } catch (exc) {
      if (token !== itemToken || isAbortError(exc)) return;
      error = exc instanceof Error ? exc.message : String(exc);
      if (reset) {
        items = [];
        total = 0;
        hasMore = false;
        resetScroll();
      }
    } finally {
      if (token === itemToken) {
        loading = false;
        loadingReset = false;
        loadingMore = false;
        if (itemAbort === controller) itemAbort = undefined;
      }
    }
  }

  function chooseLibrary(event: Event) {
    libraryId = event.currentTarget instanceof HTMLSelectElement ? event.currentTarget.value : '';
    onLibraryChange?.(libraryId, true);
    resetList();
    void loadItems(true);
  }

  function handleFilterChange() {
    resetList();
    void loadItems(true);
  }

  function scheduleSearch() {
    if (searchTimer) clearTimeout(searchTimer);
    abortItemsRequest();
    itemToken += 1;
    error = '';
    loading = true;
    loadingReset = true;
    loadingMore = false;
    searchTimer = setTimeout(() => {
      searchTimer = undefined;
      if (
        search.trim() === loadedSearch &&
        libraryId === loadedLibraryId &&
        itemType === loadedItemType &&
        sort === loadedSort
      ) {
        loading = false;
        loadingReset = false;
        return;
      }
      void loadItems(true);
    }, 250);
  }

  function canLoadMore(): boolean {
    return (
      started &&
      !disabled &&
      Boolean(libraryId) &&
      hasMore &&
      !loading &&
      !loadingLibraries &&
      !error
    );
  }

  function loadMore() {
    if (!canLoadMore()) return;
    void loadItems(false);
  }

  function retryMore() {
    error = '';
    void loadItems(false);
  }

  function maybeLoadMore() {
    if (!canLoadMore() || !listEl) return;
    if (listEl.scrollTop + listEl.clientHeight >= listEl.scrollHeight - ROW_HEIGHT * 4) {
      loadMore();
    }
  }

  function handleScroll() {
    if (!listEl) return;
    scrollTop = listEl.scrollTop;
    const height = listEl.clientHeight;
    if (height !== viewportHeight) viewportHeight = height;
    maybeLoadMore();
  }

  function loadMoreOnVisible(node: HTMLElement) {
    if (typeof IntersectionObserver === 'undefined') {
      return { destroy() {} };
    }
    const root = node.closest('.jellyfin-list');
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) loadMore();
      },
      { root, rootMargin: '160px 0px' },
    );
    observer.observe(node);
    return {
      destroy() {
        observer.disconnect();
      },
    };
  }
</script>

<div class="jellyfin-picker" style={`--jellyfin-row-height: ${ROW_HEIGHT}px`}>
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
      onclick={() => void loadLibraries(true)}
    >
      {loadingLibraries ? 'Loading…' : 'Refresh'}
    </button>
  </div>
  <div class="jellyfin-toolbar jellyfin-filters">
    <label class="field jellyfin-type-field">
      <span class="option-label">Item type</span>
      <select
        bind:value={itemType}
        onchange={handleFilterChange}
        disabled={disabled || loadingLibraries || !libraryId}
      >
        <option value="all">All types</option>
        <option value="movies">Movies</option>
        <option value="episodes">Episodes</option>
        <option value="other">Other videos</option>
      </select>
    </label>
    <label class="field jellyfin-sort-field">
      <span class="option-label">Sort by</span>
      <select
        bind:value={sort}
        onchange={handleFilterChange}
        disabled={disabled || loadingLibraries || !libraryId}
      >
        <option value="name">Name</option>
        <option value="year">Year (newest)</option>
        <option value="recent">Recently added</option>
      </select>
    </label>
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
  {#if summaryText}
    <p class="muted small jellyfin-summary" aria-live="polite">{summaryText}</p>
  {/if}

  {#if items.length > 0}
    <div
      class="jellyfin-list"
      class:loading={loadingReset}
      bind:this={listEl}
      onscroll={handleScroll}
    >
      <div
        class="jellyfin-virtual"
        style={`padding-top: ${visibleStart * ROW_HEIGHT}px; padding-bottom: ${Math.max(0, items.length - visibleEnd) * ROW_HEIGHT}px;`}
      >
        {#each visibleItems as entry (entry.id)}
          <div class="jellyfin-row">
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
          </div>
        {/each}
      </div>
      <div class="jellyfin-sentinel" use:loadMoreOnVisible aria-hidden="true"></div>
    </div>
    <div class="jellyfin-foot">
      {#if loadingMore}
        <p class="muted small" aria-live="polite">Loading more…</p>
      {:else if loadingReset}
        <p class="muted small" aria-live="polite">Updating results…</p>
      {:else if error && hasMore}
        <button type="button" class="secondary small jellyfin-retry" onclick={retryMore}>
          Retry loading more
        </button>
      {:else if !hasMore}
        <p class="muted small">End of results.</p>
      {/if}
    </div>
  {/if}

  {#if items.length === 0 && !loading && !error && libraryId && started}
    <p class="muted small">No Jellyfin video items match this view.</p>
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

  .jellyfin-type-field,
  .jellyfin-sort-field {
    flex: 1 1 150px;
    min-width: 0;
  }

  .jellyfin-refresh {
    flex: 0 0 auto;
    margin-bottom: 0.2rem;
  }

  .jellyfin-hint,
  .jellyfin-summary,
  .jellyfin-foot p {
    margin: 0;
  }

  .jellyfin-list {
    display: block;
    max-height: 300px;
    overflow-y: auto;
    padding-right: 0.15rem;
    opacity: 1;
    transition: opacity 120ms ease;
  }

  .jellyfin-list.loading {
    opacity: 0.65;
  }

  .jellyfin-row {
    height: var(--jellyfin-row-height, 58px);
    padding-bottom: 4px;
    box-sizing: border-box;
  }

  .jellyfin-sentinel {
    height: 1px;
  }

  .jellyfin-foot {
    min-height: 1.2rem;
  }

  .jellyfin-entry {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.6rem;
    width: 100%;
    height: 100%;
    min-height: 0;
    box-sizing: border-box;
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

  .jellyfin-retry {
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
