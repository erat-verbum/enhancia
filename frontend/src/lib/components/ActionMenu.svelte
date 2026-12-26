<script module lang="ts">
  let activeClose: (() => void) | null = null;
</script>

<script lang="ts">
  import { onDestroy } from 'svelte';
  import Icon from './Icon.svelte';
  import type { ActionMenuItem } from '../types';

  export let items: ActionMenuItem[] = [];
  export let label = 'Actions';
  export let title = 'Actions';

  let open = false;

  function close() {
    if (!open) return;
    open = false;
    if (activeClose === close) activeClose = null;
  }

  function openMenu() {
    if (activeClose && activeClose !== close) activeClose();
    activeClose = close;
    open = true;
  }

  function toggle(event: MouseEvent) {
    event.stopPropagation();
    if (open) close();
    else openMenu();
  }

  function handleWindowClick() {
    if (open) close();
  }

  function handleWindowKeydown(event: KeyboardEvent) {
    if (open && event.key === 'Escape') close();
  }

  function select(item: ActionMenuItem) {
    if (item.disabled) return;
    close();
    item.onSelect();
  }

  onDestroy(() => {
    if (activeClose === close) activeClose = null;
  });
</script>

<svelte:window onclick={handleWindowClick} onkeydown={handleWindowKeydown} />

<div class="action-menu">
  <button
    type="button"
    class="icon-button action-menu-trigger"
    aria-label={label}
    title={title}
    aria-haspopup="menu"
    aria-expanded={open}
    onclick={toggle}
  >
    <Icon name="more" size={16} />
  </button>
  {#if open}
    <div
      class="action-menu-panel"
      role="menu"
      tabindex="-1"
      onclick={(event) => event.stopPropagation()}
      onkeydown={(event) => {
        if (event.key === 'Escape') {
          event.stopPropagation();
          close();
        }
      }}
    >
      {#each items as item}
        <button
          type="button"
          role="menuitem"
          disabled={item.disabled}
          class:danger={item.danger}
          onclick={() => select(item)}
        >
          {item.label}
        </button>
      {/each}
    </div>
  {/if}
</div>

<style>
  .action-menu {
    position: relative;
    display: inline-flex;
    flex-shrink: 0;
  }

  .action-menu-trigger {
    flex-shrink: 0;
  }

  .action-menu-trigger[aria-expanded='true'] {
    color: var(--text);
    background: var(--panel-2);
  }

  .action-menu-panel {
    position: absolute;
    top: calc(100% + 0.3rem);
    right: 0;
    z-index: 25;
    min-width: 170px;
    padding: 0.3rem;
    display: flex;
    flex-direction: column;
    gap: 2px;
    background: var(--bg-elevated);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    box-shadow: 0 12px 30px rgba(0, 0, 0, 0.45);
  }

  .action-menu-panel button {
    width: 100%;
    min-height: 30px;
    padding: 0.35rem 0.5rem;
    justify-content: flex-start;
    text-align: left;
    background: transparent;
    border-color: transparent;
    color: var(--text);
    font-size: 0.8rem;
    white-space: nowrap;
  }

  .action-menu-panel button:hover:not(:disabled) {
    background: var(--panel-2);
    border-color: var(--border-soft);
  }

  .action-menu-panel button.danger {
    color: #f09090;
  }

  .action-menu-panel button.danger:hover:not(:disabled) {
    background: var(--danger-soft);
    border-color: rgba(226, 100, 100, 0.45);
  }
</style>
