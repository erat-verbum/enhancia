<script lang="ts">
  import { onMount } from 'svelte';
  import { api } from '../api';
  import { formatBytes } from '../format';
  import Icon from './Icon.svelte';
  import type { LibraryEntry, LibraryListing } from '../types';

  export let onSelect: (entry: LibraryEntry) => void;
  export let selectedPath: string | null = null;
  export let onFileChanged: ((oldRel: string, newRel: string | null) => void) | null = null;
  export let initialPath = '';
  export let onPathChange: ((path: string) => void) | null = null;
  export let onListing: ((listing: LibraryListing) => void) | null = null;
  export let refreshKey = 0;

  let path = '';
  let listing: LibraryListing | null = null;
  let loading = false;
  let error = '';
  let notice = '';
  let loadToken = 0;
  let renaming: string | null = null;
  let renameValue = '';
  let busy = false;
  let started = false;
  let lastInitialPath = initialPath;
  let lastRefreshKey = refreshKey;
  let lastReportedPath = initialPath;

  $: if (started && (initialPath !== lastInitialPath || refreshKey !== lastRefreshKey)) {
    const pathChanged = initialPath !== lastInitialPath;
    const refreshChanged = refreshKey !== lastRefreshKey;
    lastInitialPath = initialPath;
    lastRefreshKey = refreshKey;
    if (pathChanged && initialPath !== path) {
      void load(initialPath);
    } else if (refreshChanged) {
      void load();
    }
  }

  async function load(target = path) {
    const token = ++loadToken;
    loading = true;
    error = '';
    try {
      const result = await api.library(target);
      if (token !== loadToken) return;
      listing = result;
      path = result.path;
      onListing?.(result);
      if (result.path !== lastReportedPath) {
        lastReportedPath = result.path;
        onPathChange?.(result.path);
      }
    } catch (exc) {
      if (token !== loadToken) return;
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      if (token === loadToken) loading = false;
    }
  }

  function goUp() {
    if (!path) return;
    renaming = null;
    const index = path.lastIndexOf('/');
    load(index === -1 ? '' : path.slice(0, index));
  }

  function startRename(entry: LibraryEntry) {
    renaming = entry.relpath;
    renameValue = entry.name;
    error = '';
    notice = '';
  }

  function cancelRename() {
    renaming = null;
    renameValue = '';
  }

  async function submitRename(event: Event, entry: LibraryEntry) {
    event.preventDefault();
    if (busy) return;
    const name = renameValue.trim();
    if (!name) {
      error = 'Enter a file name.';
      return;
    }
    if (name === entry.name) {
      cancelRename();
      return;
    }
    error = '';
    notice = '';
    busy = true;
    try {
      const result = await api.renameLibraryFile(entry.relpath, name);
      if (onFileChanged) onFileChanged(entry.relpath, result.relpath);
      cancelRename();
      const slash = result.relpath.lastIndexOf('/');
      await load(slash === -1 ? '' : result.relpath.slice(0, slash));
      notice = `Renamed to ${name}.`;
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      busy = false;
    }
  }

  async function removeFile(entry: LibraryEntry) {
    if (busy) return;
    if (!confirm(`Delete "${entry.relpath}" from the library? This cannot be undone.`)) return;
    error = '';
    notice = '';
    busy = true;
    try {
      await api.deleteLibraryFile(entry.relpath);
      if (onFileChanged) onFileChanged(entry.relpath, null);
      await load(path);
      notice = `Deleted ${entry.name}.`;
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      busy = false;
    }
  }

  onMount(() => {
    started = true;
    void load(initialPath);
  });
</script>

<div class="library-picker">
  <div class="library-toolbar">
    <button type="button" class="secondary" disabled={!path || loading} onclick={goUp}>↑ Up</button>
    <span class="library-path">/{path}</span>
    <button type="button" class="secondary" disabled={loading} onclick={() => load()}>Refresh</button>
  </div>
  {#if error}
    <p class="error">{error}</p>
  {/if}
  {#if notice}
    <p class="success small">{notice}</p>
  {/if}
  {#if loading && !listing}
    <p class="muted">Loading library…</p>
  {:else if listing}
    <div class="library-list">
      {#each listing.entries as entry (entry.relpath)}
        {#if entry.type === 'directory'}
          <button
            type="button"
            class="library-entry directory"
            disabled={loading || busy}
            onclick={() => {
              renaming = null;
              load(entry.relpath);
            }}
          >
            <span class="entry-icon"><Icon name="folder" size={15} /></span>
            <span class="entry-name truncate">{entry.name}</span>
          </button>
        {:else if renaming === entry.relpath}
          <form class="library-rename" onsubmit={(event) => submitRename(event, entry)}>
            <input
              type="text"
              bind:value={renameValue}
              aria-label={`New filename for ${entry.name}`}
              disabled={busy}
            />
            <button type="submit" class="secondary small" disabled={busy}>Save</button>
            <button type="button" class="secondary small" disabled={busy} onclick={cancelRename}>
              Cancel
            </button>
          </form>
        {:else}
          <div class="library-entry-row">
            <button
              type="button"
              class="library-entry file"
              class:selected={selectedPath === entry.relpath}
              disabled={busy}
              onclick={() => onSelect(entry)}
            >
              <span class="entry-icon"><Icon name="video" size={15} /></span>
              <span class="entry-name truncate">{entry.name}</span>
              <span class="entry-size">{formatBytes(entry.size)}</span>
            </button>
            <button
              type="button"
              class="icon-button library-manage"
              aria-label={`Rename ${entry.name}`}
              title="Rename file"
              disabled={busy}
              onclick={() => startRename(entry)}
            >
              <Icon name="pencil" size={14} />
            </button>
            <button
              type="button"
              class="icon-button library-manage"
              aria-label={`Delete ${entry.name}`}
              title="Delete file"
              disabled={busy}
              onclick={() => removeFile(entry)}
            >
              <Icon name="trash" size={14} />
            </button>
          </div>
        {/if}
      {:else}
        <p class="muted">No subfolders or MKV files here.</p>
      {/each}
    </div>
  {/if}
</div>
