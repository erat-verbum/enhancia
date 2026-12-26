<script lang="ts">
  import PageHeader from '../lib/components/PageHeader.svelte';
  import { navigateMediaTab, route } from '../lib/router';
  import type { AppState } from '../lib/types';
  import LibraryView from './LibraryView.svelte';
  import PreviewsView from './PreviewsView.svelte';

  export let state: AppState;

  $: tab = $route.mediaTab;
</script>

<div class="page media-page">
  <PageHeader
    title="Media"
    description="Browse shared library sources and review preview renders."
  />

  <div class="segmented media-tabs" role="tablist" aria-label="Media">
    <button
      type="button"
      role="tab"
      class:active={tab === 'library'}
      aria-selected={tab === 'library'}
      onclick={() => navigateMediaTab('library')}
    >
      Library
    </button>
    <button
      type="button"
      role="tab"
      class:active={tab === 'review'}
      aria-selected={tab === 'review'}
      onclick={() => navigateMediaTab('review')}
    >
      Review
      {#if state.preview_sessions.length > 0}
        <span class="tab-count">{state.preview_sessions.length}</span>
      {/if}
    </button>
  </div>

  {#if tab === 'library'}
    <LibraryView {state} />
  {:else}
    <PreviewsView {state} />
  {/if}
</div>

<style>
  .media-page {
    gap: 1rem;
  }

  .media-tabs {
    align-self: flex-start;
  }

  .tab-count {
    margin-left: 0.3rem;
    padding: 0.02rem 0.38rem;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.07);
    font-size: 0.72rem;
    color: inherit;
  }
</style>
