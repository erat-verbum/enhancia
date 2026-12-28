<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { focusInitial, restoreFocus, trapTabKey } from '../focus';
  import Icon from './Icon.svelte';

  export let title: string;
  export let description = '';
  export let closeLabel = 'Close';
  export let modalClass = '';
  export let canClose = true;
  export let onClose: () => void;

  let dialogEl: HTMLDivElement;
  let previousFocus: HTMLElement | null = null;

  onMount(() => {
    previousFocus =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    focusInitial(dialogEl, '.modal-body');
  });

  onDestroy(() => {
    restoreFocus(previousFocus);
  });

  function handleWindowKeydown(event: KeyboardEvent) {
    if (event.defaultPrevented) return;
    if (event.key === 'Escape' && canClose) onClose();
  }

  function handleDialogKeydown(event: KeyboardEvent) {
    if (event.key === 'Tab') trapTabKey(event, dialogEl);
  }
</script>

<svelte:window onkeydown={handleWindowKeydown} />

<div
  class="modal-backdrop"
  role="presentation"
  onclick={() => {
    if (canClose) onClose();
  }}
>
  <div
    bind:this={dialogEl}
    class={`modal card ${modalClass}`}
    role="dialog"
    aria-modal="true"
    aria-label={title}
    tabindex="-1"
    onkeydown={handleDialogKeydown}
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
