<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { focusInitial, restoreFocus, trapTabKey } from '../focus';
  import Icon from './Icon.svelte';

  export let title: string;
  export let subtitle = '';
  export let canClose = true;
  export let onClose: () => void;
  export let panelClass = '';

  let drawerEl: HTMLDivElement;
  let previousFocus: HTMLElement | null = null;

  onMount(() => {
    previousFocus =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    focusInitial(drawerEl, '.drawer-body');
  });

  onDestroy(() => {
    restoreFocus(previousFocus);
  });

  function handleWindowKeydown(event: KeyboardEvent) {
    if (event.defaultPrevented) return;
    if (event.key === 'Escape' && canClose) onClose();
  }

  function closeFromDismiss() {
    if (canClose) onClose();
  }

  function handleDialogKeydown(event: KeyboardEvent) {
    if (event.key === 'Tab') trapTabKey(event, drawerEl);
  }
</script>

<svelte:window onkeydown={handleWindowKeydown} />

<div class="drawer-backdrop" role="presentation" onclick={closeFromDismiss}>
  <div
    bind:this={drawerEl}
    class={`inspector-drawer ${panelClass}`}
    role="dialog"
    aria-modal="true"
    aria-label={title}
    tabindex="-1"
    onkeydown={handleDialogKeydown}
    onclick={(event) => event.stopPropagation()}
  >
    <header class="drawer-head">
      <div class="drawer-heading">
        <h2>{title}</h2>
        {#if subtitle}<p class="muted small">{subtitle}</p>{/if}
      </div>
      <button
        type="button"
        class="icon-button"
        aria-label="Close inspector"
        title="Close"
        disabled={!canClose}
        onclick={onClose}
      >
        <Icon name="close" size={16} />
      </button>
    </header>
    <div class="drawer-body">
      <slot />
    </div>
  </div>
</div>
