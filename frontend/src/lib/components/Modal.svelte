<script lang="ts">
  import Icon from './Icon.svelte';

  export let title: string;
  export let description = '';
  export let closeLabel = 'Close';
  export let modalClass = '';
  export let canClose = true;
  export let onClose: () => void;
</script>

<svelte:window
  onkeydown={(event) => {
    if (event.key === 'Escape' && canClose) onClose();
  }}
/>

<div
  class="modal-backdrop"
  role="presentation"
  onclick={() => {
    if (canClose) onClose();
  }}
>
  <div
    class={`modal card ${modalClass}`}
    role="dialog"
    aria-modal="true"
    aria-label={title}
    tabindex="-1"
    onclick={(event) => event.stopPropagation()}
  >
    <header class="modal-head">
      <div class="modal-heading">
        <h2>{title}</h2>
        {#if description}<p class="muted small">{description}</p>{/if}
      </div>
      <button
        type="button"
        class="icon-button"
        aria-label={closeLabel}
        title="Close"
        disabled={!canClose}
        onclick={onClose}
      >
        <Icon name="close" size={16} />
      </button>
    </header>
    <div class="modal-body">
      <slot />
    </div>
    {#if $$slots.footer}
      <footer class="modal-foot">
        <slot name="footer" />
      </footer>
    {/if}
  </div>
</div>
