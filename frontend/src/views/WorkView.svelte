<script lang="ts">
  import PageHeader from '../lib/components/PageHeader.svelte';
  import type { AppState } from '../lib/types';
  import HistoryView from './HistoryView.svelte';
  import QueueView from './QueueView.svelte';

  export let state: AppState;
</script>

<div class="page work-page">
  <PageHeader
    title="Work"
    description="Active queues and finished work across the orchestrator."
  />
  <QueueView {state} />
  <HistoryView {state} />
</div>

<style>
  .work-page {
    display: flex;
    flex-direction: column;
    gap: 1.25rem;
  }
</style>
