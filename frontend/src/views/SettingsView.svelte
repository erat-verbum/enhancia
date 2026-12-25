<script lang="ts">
  import { api } from '../lib/api';
  import { DAY_LABELS } from '../lib/format';
  import type { AppState, Settings } from '../lib/types';

  export let state: AppState;

  let form: Settings = structuredClone(state.settings);
  let skipText = form.skip_dates.join(', ');
  let error = '';
  let message = '';
  let saving = false;
  let nextKey = 0;
  let weeklyKeys = form.weekly_windows.map(() => ++nextKey);
  let extraKeys = form.extra_windows.map(() => ++nextKey);

  function todayInZone(timeZone: string): string {
    try {
      const parts = new Intl.DateTimeFormat('en-CA', {
        timeZone,
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
      }).formatToParts(new Date());
      const get = (type: string) => parts.find((part) => part.type === type)?.value ?? '';
      return `${get('year')}-${get('month')}-${get('day')}`;
    } catch {
      const now = new Date();
      const month = String(now.getMonth() + 1).padStart(2, '0');
      const day = String(now.getDate()).padStart(2, '0');
      return `${now.getFullYear()}-${month}-${day}`;
    }
  }

  const commonZones = [
    'UTC',
    'Europe/London',
    'Europe/Berlin',
    'Europe/Madrid',
    'Europe/Lisbon',
    'America/New_York',
    'America/Chicago',
    'America/Los_Angeles',
    'Asia/Tokyo',
    'Australia/Sydney',
  ];

  function reset() {
    form = structuredClone(state.settings);
    skipText = form.skip_dates.join(', ');
    weeklyKeys = form.weekly_windows.map(() => ++nextKey);
    extraKeys = form.extra_windows.map(() => ++nextKey);
    error = '';
    message = '';
  }

  function addWeeklyWindow() {
    form.weekly_windows = [
      ...form.weekly_windows,
      { days: [0, 1, 2, 3, 4], start: '23:00', end: '07:00' },
    ];
    weeklyKeys = [...weeklyKeys, ++nextKey];
  }

  function removeWeeklyWindow(index: number) {
    form.weekly_windows = form.weekly_windows.filter((_, i) => i !== index);
    weeklyKeys = weeklyKeys.filter((_, i) => i !== index);
  }

  function addExtraWindow() {
    form.extra_windows = [
      ...form.extra_windows,
      { date: todayInZone(form.timezone), start: '12:00', end: '14:00' },
    ];
    extraKeys = [...extraKeys, ++nextKey];
  }

  function removeExtraWindow(index: number) {
    form.extra_windows = form.extra_windows.filter((_, i) => i !== index);
    extraKeys = extraKeys.filter((_, i) => i !== index);
  }

  async function save() {
    saving = true;
    error = '';
    message = '';
    const payload: Settings = {
      ...form,
      inter_stage_delay_seconds: Number(form.inter_stage_delay_seconds) || 0,
      skip_dates: skipText
        .split(/[\s,]+/)
        .map((value) => value.trim())
        .filter((value) => value.length > 0),
    };
    try {
      const saved = await api.saveSettings(payload);
      form = structuredClone(saved);
      skipText = saved.skip_dates.join(', ');
      if (weeklyKeys.length !== form.weekly_windows.length) {
        weeklyKeys = form.weekly_windows.map(() => ++nextKey);
      }
      if (extraKeys.length !== form.extra_windows.length) {
        extraKeys = form.extra_windows.map(() => ++nextKey);
      }
      message = 'Settings saved.';
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      saving = false;
    }
  }
</script>

<div class="page narrow-page">
  <div class="page-head">
    <h2>Settings</h2>
    <p class="muted small">Time-window schedule, worker endpoints and queue timing.</p>
  </div>
  {#if error}<p class="error">{error}</p>{/if}
  {#if message}<p class="success">{message}</p>{/if}

  <fieldset class="form-fieldset" disabled={saving}>
  <section class="panel">
    <h3>Workers</h3>
    <div class="workers-grid">
      {#each state.workers as worker}
        <div class="worker-card">
          <div class="worker-head">
            <span class={`health-dot ${state.worker_health[worker.id] ? 'online' : 'offline'}`}></span>
            <strong>{worker.label}</strong>
            <span class="muted small">{state.worker_health[worker.id] ? 'online' : 'offline'}</span>
          </div>
          <input
            type="url"
            aria-label={`${worker.label} URL`}
            value={form.workers[worker.id] ?? ''}
            oninput={(event) => (form.workers = { ...form.workers, [worker.id]: event.currentTarget.value })}
          />
        </div>
      {/each}
    </div>
  </section>

  <section class="panel">
    <h3>Queues and execution</h3>
    <div class="form-grid">
      <label class="field">
        <span class="option-label">Inter-stage delay (seconds)</span>
        <input type="number" min="0" step="1" bind:value={form.inter_stage_delay_seconds} />
        <span class="option-help">Wait after a stage completes before submitting the next stage.</span>
      </label>
      <label class="checkbox-field">
        <input type="checkbox" bind:checked={form.priority_bypass_windows} />
        Priority items may bypass time windows
      </label>
    </div>
  </section>

  <section class="panel">
    <h3>Time windows</h3>
    <p class="muted small">
      When disabled, window-restricted stages run at any time. Days are local to the timezone
      below. A window whose end is earlier than its start crosses midnight.
    </p>
    <div class="form-grid">
      <label class="checkbox-field">
        <input type="checkbox" bind:checked={form.schedule_enabled} />
        Enable time-window schedule
      </label>
      <label class="field">
        <span class="option-label">Timezone</span>
        <input type="text" list="timezone-options" bind:value={form.timezone} />
        <datalist id="timezone-options">
          {#each commonZones as zone}<option value={zone}></option>{/each}
        </datalist>
      </label>
    </div>

    <h4>Weekly windows</h4>
    {#if form.weekly_windows.length === 0}
      <p class="muted small">No weekly windows defined.</p>
    {/if}
    {#each form.weekly_windows as window, index (weeklyKeys[index])}
      <div class="window-row">
        <div class="day-picks">
          {#each DAY_LABELS as label, dayIndex}
            <label class="day-pick">
              <input type="checkbox" bind:group={window.days} value={dayIndex} />
              {label}
            </label>
          {/each}
        </div>
        <label class="inline-field">
          From <input type="time" bind:value={window.start} />
        </label>
        <label class="inline-field">
          To <input type="time" bind:value={window.end} />
        </label>
        <button type="button" class="icon-button danger" title="Remove window" onclick={() => removeWeeklyWindow(index)}>
          ✕
        </button>
      </div>
    {/each}
    <button type="button" class="secondary" onclick={addWeeklyWindow}>+ Add weekly window</button>

    <h4>Date exceptions</h4>
    <div class="form-grid">
      <label class="field">
        <span class="option-label">Skip dates</span>
        <input type="text" placeholder="YYYY-MM-DD, YYYY-MM-DD" bind:value={skipText} />
        <span class="option-help">No restricted work on these calendar dates (comma or space separated).</span>
      </label>
    </div>
    {#each form.extra_windows as window, index (extraKeys[index])}
      <div class="window-row">
        <label class="inline-field">
          Date <input type="date" bind:value={window.date} />
        </label>
        <label class="inline-field">
          From <input type="time" bind:value={window.start} />
        </label>
        <label class="inline-field">
          To <input type="time" bind:value={window.end} />
        </label>
        <button type="button" class="icon-button danger" title="Remove extra window" onclick={() => removeExtraWindow(index)}>
          ✕
        </button>
      </div>
    {/each}
    <button type="button" class="secondary" onclick={addExtraWindow}>+ Add one-off window</button>
  </section>

  <div class="actions-row">
    <button type="button" class="primary" disabled={saving} onclick={save}>
      {saving ? 'Saving…' : 'Save settings'}
    </button>
    <button type="button" class="secondary" disabled={saving} onclick={reset}>Reset</button>
  </div>
  </fieldset>
</div>
