<script lang="ts">
  export let title: string;
  export let description = '';
</script>

<header class="page-head">
  <div class="page-head-copy">
    <h2>{title}</h2>
    {#if description}
      <p class="page-description">{description}</p>
    {/if}
  </div>
  <div class="page-head-actions">
    <slot name="actions" />
  </div>
</header>
