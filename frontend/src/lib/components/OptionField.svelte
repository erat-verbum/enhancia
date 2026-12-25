<script lang="ts">
  import type { OptionSpec } from '../types';

  export let spec: OptionSpec;
  export let value: unknown;
  export let disabled = false;
  export let onValue: (value: unknown) => void;

  let listError = '';
  let lastSpec = spec;
  let lastValue = value;

  $: if (spec !== lastSpec || value !== lastValue) {
    lastSpec = spec;
    lastValue = value;
    listError = '';
  }

  $: listText = Array.isArray(value) ? (value as unknown[]).join(', ') : '';

  function parseStringList(raw: string): string[] {
    return raw
      .split(',')
      .map((part) => part.trim())
      .filter((part) => part.length > 0);
  }

  function parseIntegerList(raw: string): number[] | null {
    const parts = raw
      .split(',')
      .map((part) => part.trim())
      .filter((part) => part.length > 0);
    const numbers: number[] = [];
    for (const part of parts) {
      if (!/^-?\d+$/.test(part)) return null;
      const parsed = Number.parseInt(part, 10);
      if (spec.minimum !== undefined && parsed < spec.minimum) return null;
      numbers.push(parsed);
    }
    return numbers;
  }

  function commitList(raw: string, input: HTMLInputElement) {
    let parsed: unknown;
    if (spec.type === 'string_list') {
      parsed = parseStringList(raw);
    } else {
      parsed = parseIntegerList(raw);
      if (parsed === null) {
        listError = 'Enter valid integers separated by commas.';
        input.value = listText;
        return;
      }
    }
    listError = '';
    if (Array.isArray(parsed) && parsed.length === 0 && !spec.has_default) parsed = undefined;
    onValue(parsed);
  }
</script>

<label class="option-field" title={spec.description}>
  <span class="option-label">{spec.label}{#if spec.required} *{/if}</span>
  {#if spec.type === 'enum'}
    <select
      {disabled}
      value={value === undefined || value === null ? '' : String(value)}
      onchange={(event) => {
        const chosen = event.currentTarget.value;
        onValue(chosen === '' ? undefined : chosen);
      }}
    >
      {#if !spec.has_default}
        <option value="">— choose —</option>
      {/if}
      {#each spec.choices ?? [] as choice}
        <option value={choice}>{choice}</option>
      {/each}
    </select>
  {:else if spec.type === 'boolean'}
    <input
      type="checkbox"
      {disabled}
      checked={value === true}
      onchange={(event) => onValue(event.currentTarget.checked)}
    />
  {:else if spec.type === 'integer'}
    <input
      type="number"
      min={spec.minimum ?? undefined}
      step="1"
      {disabled}
      value={value === undefined || value === null ? '' : String(value)}
      oninput={(event) => {
        const raw = event.currentTarget.value.trim();
        if (raw === '') {
          onValue(undefined);
          return;
        }
        const parsed = Number.parseInt(raw, 10);
        if (!Number.isNaN(parsed)) onValue(parsed);
      }}
    />
  {:else if spec.type === 'string_list' || spec.type === 'integer_list'}
    <input
      type="text"
      {disabled}
      placeholder="comma-separated; empty = all"
      value={listText}
      oninput={() => (listError = '')}
      onchange={(event) => commitList(event.currentTarget.value, event.currentTarget)}
    />
    {#if listError}<span class="field-error">{listError}</span>{/if}
  {:else}
    <input
      type="text"
      {disabled}
      value={value === undefined || value === null ? '' : String(value)}
      oninput={(event) => {
        const raw = event.currentTarget.value;
        onValue(raw === '' && !spec.required ? undefined : raw);
      }}
    />
  {/if}
  {#if spec.description}
    <span class="option-help">{spec.description}</span>
  {/if}
</label>
