<script lang="ts">
  import Icon from './Icon.svelte';
  export let title: string;
  export let subtitle = '';
  export let onClose: () => void;
  export let panelClass = '';
</script>

<svelte:window
  onkeydown={(event) => {
    if (event.key === 'Escape') onClose();
  }}
/>

<div class="drawer-backdrop" role="presentation" onclick={onClose}>
  <aside
    class={`inspector-drawer ${panelClass}`}
    role="dialog"
    aria-modal="true"
    aria-label={title}
    tabindex="-1"
    onclick={(event) => event.stopPropagation()}
  >
    <header class="drawer-head">
      <div class="drawer-heading">
        <h2>{title}</h2>
        {#if subtitle}<p class="muted small">{subtitle}</p>{/if}
      </div>
      <button type="button" class="icon-button" aria-label="Close inspector" title="Close" onclick={onClose}>
        <Icon name="close" size={16} />
      </button>
    </header>
    <div class="drawer-body">
      <slot />
    </div>
  </aside>
</div>
