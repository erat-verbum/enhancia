<script module lang="ts">
  let activeClose: (() => void) | null = null;
</script>

<script lang="ts">
  import { onDestroy, onMount, tick } from 'svelte';
  import Icon from './Icon.svelte';
  import type { ActionMenuItem } from '../types';

  export let items: ActionMenuItem[] = [];
  export let label = 'Actions';
  export let title = 'Actions';

  let open = false;
  let triggerEl: HTMLButtonElement;
  let panelEl: HTMLDivElement;
  let previousFocus: HTMLElement | null = null;

  function enabledMenuItems(): HTMLButtonElement[] {
    return panelEl
      ? Array.from(
          panelEl.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)'),
        )
      : [];
  }

  function close(restoreToTrigger = false) {
    if (!open) return;
    open = false;
    if (activeClose === close) activeClose = null;
    if (restoreToTrigger) {
      const target =
        previousFocus && previousFocus.isConnected ? previousFocus : triggerEl;
      target?.focus({ preventScroll: true });
    }
    previousFocus = null;
  }

  function openMenu() {
    if (activeClose && activeClose !== close) activeClose();
    activeClose = close;
    previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    open = true;
    void tick().then(() => {
      if (!open) return;
      const first = enabledMenuItems()[0];
      (first ?? panelEl)?.focus({ preventScroll: true });
    });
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
    if (!open || event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    event.stopImmediatePropagation();
    close(true);
  }

  function handlePanelKeydown(event: KeyboardEvent) {
    if (!open) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      event.stopImmediatePropagation();
      close(true);
      return;
    }
    const entries = enabledMenuItems();
    if (entries.length === 0) return;
    const current = entries.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      entries[(current + 1 + entries.length) % entries.length].focus();
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      entries[(current - 1 + entries.length) % entries.length].focus();
    } else if (event.key === 'Home') {
      event.preventDefault();
      entries[0].focus();
    } else if (event.key === 'End') {
      event.preventDefault();
      entries[entries.length - 1].focus();
    }
  }

  function select(item: ActionMenuItem) {
    if (item.disabled) return;
    close();
    triggerEl?.focus({ preventScroll: true });
    item.onSelect();
  }

  onMount(() => {
    window.addEventListener('keydown', handleWindowKeydown, true);
  });

  onDestroy(() => {
    window.removeEventListener('keydown', handleWindowKeydown, true);
    if (activeClose === close) activeClose = null;
  });
</script>

<svelte:window onclick={handleWindowClick} />

<div class="action-menu">
  <button
    bind:this={triggerEl}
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
      bind:this={panelEl}
      class="action-menu-panel"
      role="menu"
      tabindex="-1"
      onclick={(event) => event.stopPropagation()}
      onkeydown={handlePanelKeydown}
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
