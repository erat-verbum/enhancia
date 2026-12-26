<script lang="ts">
  import PageHeader from '../lib/components/PageHeader.svelte';
  import { navigateSetupTab, route } from '../lib/router';
  import type { AppState } from '../lib/types';
  import PipelinesView from './PipelinesView.svelte';
  import SettingsView from './SettingsView.svelte';

  export let state: AppState;

  $: activeTab = $route.setupTab;
</script>

<div class="page setup-page">
  <PageHeader
    title="Setup"
    description="Pipeline templates, workers and the normal-queue schedule."
  />

  <div class="segmented setup-tabs" role="tablist" aria-label="Setup">
    <button
      type="button"
      role="tab"
      class:active={activeTab === 'pipelines'}
      aria-selected={activeTab === 'pipelines'}
      onclick={() => navigateSetupTab('pipelines')}
    >
      Pipelines
    </button>
    <button
      type="button"
      role="tab"
      class:active={activeTab === 'settings'}
      aria-selected={activeTab === 'settings'}
      onclick={() => navigateSetupTab('settings')}
    >
      Schedule &amp; Workers
    </button>
  </div>

  {#if activeTab === 'pipelines'}
    <PipelinesView {state} />
  {:else}
    <SettingsView {state} />
  {/if}
</div>

<style>
  .setup-tabs {
    align-self: flex-start;
  }
</style>
