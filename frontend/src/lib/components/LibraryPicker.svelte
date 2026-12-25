<script lang="ts">
  import { onMount } from 'svelte';
  import { api } from '../api';
  import { formatBytes } from '../format';
  import type { LibraryEntry, LibraryListing } from '../types';

  export let onSelect: (entry: LibraryEntry) => void;
  export let selectedPath: string | null = null;

  let path = '';
  let listing: LibraryListing | null = null;
  let loading = false;
  let error = '';
  let loadToken = 0;

  async function load(target = path) {
    const token = ++loadToken;
    loading = true;
    error = '';
    try {
      const result = await api.library(target);
      if (token !== loadToken) return;
      listing = result;
      path = result.path;
    } catch (exc) {
      if (token !== loadToken) return;
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      if (token === loadToken) loading = false;
    }
  }

  function goUp() {
    if (!path) return;
    const index = path.lastIndexOf('/');
    load(index === -1 ? '' : path.slice(0, index));
  }

  onMount(() => {
    void load('');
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
  {#if loading && !listing}
    <p class="muted">Loading library…</p>
  {:else if listing}
    <div class="library-list">
      {#each listing.entries as entry}
        {#if entry.type === 'directory'}
          <button type="button" class="library-entry directory" disabled={loading} onclick={() => load(entry.relpath)}>
            📁 {entry.name}
          </button>
        {:else}
          <button
            type="button"
            class="library-entry file"
            class:selected={selectedPath === entry.relpath}
            onclick={() => onSelect(entry)}
          >
            🎬 {entry.name}
            <span class="entry-size">{formatBytes(entry.size)}</span>
          </button>
        {/if}
      {:else}
        <p class="muted">No subfolders or MKV files here.</p>
      {/each}
    </div>
  {/if}
</div>
