<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { api } from '../lib/api';
  import { DAY_LABELS } from '../lib/format';
  import { describeSchedule } from '../lib/schedule';
  import type { AppState, Settings } from '../lib/types';

  export let state: AppState;

  let form: Settings = structuredClone(state.settings);
  let skipText = form.skip_dates.join(', ');
  let error = '';
  let message = '';
  let saving = false;
  let clearJellyfinKey = false;
  let jellyfinTesting = false;
  let jellyfinTestToken = 0;
  let jellyfinTestMessage = '';
  let jellyfinTestError = '';
  let now = new Date();
  let timer: ReturnType<typeof setInterval> | undefined;
  let savedSnapshot = JSON.stringify(form);

  $: skipDates = skipText
    .split(/[\s,]+/)
    .map((value) => value.trim())
    .filter((value) => value.length > 0);
  $: jellyfinPayload = clearJellyfinKey
    ? { url: form.jellyfin.url.trim(), api_key: '', clear_api_key: true }
    : { url: form.jellyfin.url.trim(), api_key: form.jellyfin.api_key.trim() };
  $: payload = {
    ...form,
    inter_stage_delay_seconds: Number(form.inter_stage_delay_seconds) || 0,
    skip_dates: skipDates,
    jellyfin: jellyfinPayload,
  };
  $: dirty = JSON.stringify(payload) !== savedSnapshot;
  $: scheduleSummary = describeSchedule(payload, now);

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

  onMount(() => {
    timer = setInterval(() => {
      now = new Date();
    }, 30_000);
  });

  onDestroy(() => {
    if (timer) clearInterval(timer);
  });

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
      const current = new Date();
      const month = String(current.getMonth() + 1).padStart(2, '0');
      const day = String(current.getDate()).padStart(2, '0');
      return `${current.getFullYear()}-${month}-${day}`;
    }
  }

  function invalidateJellyfinTest() {
    jellyfinTestToken += 1;
    jellyfinTesting = false;
    jellyfinTestMessage = '';
    jellyfinTestError = '';
  }

  function reset() {
    form = structuredClone(state.settings);
    skipText = form.skip_dates.join(', ');
    savedSnapshot = JSON.stringify(form);
    clearJellyfinKey = false;
    invalidateJellyfinTest();
    error = '';
    message = '';
  }

  function jellyfinUrlEdited() {
    invalidateJellyfinTest();
  }

  function jellyfinKeyEdited() {
    clearJellyfinKey = false;
    invalidateJellyfinTest();
  }

  async function testJellyfin() {
    const token = ++jellyfinTestToken;
    jellyfinTesting = true;
    jellyfinTestMessage = '';
    jellyfinTestError = '';
    try {
      const result = await api.testJellyfin(
        form.jellyfin.url.trim() || undefined,
        form.jellyfin.api_key.trim() || undefined,
      );
      if (token !== jellyfinTestToken) return;
      const server = `${result.server_name ?? 'Jellyfin'}${
        result.version ? ` ${result.version}` : ''
      }`;
      const libraries = `${result.library_count} librar${
        result.library_count === 1 ? 'y' : 'ies'
      }`;
      if (result.plugin_ready) {
        jellyfinTestMessage = `Connected to ${server} · ${libraries} · plugin ${
          result.plugin_version ?? 'ready'
        }`;
      } else {
        const pluginError = result.plugin_error ? ` (${result.plugin_error})` : '';
        jellyfinTestMessage =
          `Connected to ${server} · ${libraries}, but the Enhancia plugin was not detected` +
          `${pluginError}. Install it on Jellyfin to deliver results back.`;
      }
    } catch (exc) {
      if (token !== jellyfinTestToken) return;
      jellyfinTestError = exc instanceof Error ? exc.message : String(exc);
    } finally {
      if (token === jellyfinTestToken) jellyfinTesting = false;
    }
  }

  function addWeeklyWindow() {
    form.weekly_windows = [
      ...form.weekly_windows,
      { days: [0, 1, 2, 3, 4], start: '23:00', end: '07:00' },
    ];
    message = '';
  }

  function removeWeeklyWindow(index: number) {
    form.weekly_windows = form.weekly_windows.filter((_, i) => i !== index);
    message = '';
  }

  function addExtraWindow() {
    form.extra_windows = [
      ...form.extra_windows,
      { date: todayInZone(form.timezone), start: '12:00', end: '14:00' },
    ];
    message = '';
  }

  function removeExtraWindow(index: number) {
    form.extra_windows = form.extra_windows.filter((_, i) => i !== index);
    message = '';
  }

  async function save() {
    saving = true;
    error = '';
    message = '';
    invalidateJellyfinTest();
    try {
      const saved = await api.saveSettings(payload);
      form = structuredClone(saved);
      skipText = saved.skip_dates.join(', ');
      savedSnapshot = JSON.stringify(saved);
      clearJellyfinKey = false;
      message = 'Settings saved.';
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      saving = false;
    }
  }
</script>

<fieldset class="form-fieldset settings-form setup-tab-content" disabled={saving}>
  <section class="panel">
    <div class="panel-head">
      <div>
        <h3>Workers</h3>
        <p class="section-help">Base URLs for the three enhancia worker containers.</p>
      </div>
    </div>
    <div class="workers-grid">
      {#each state.workers as worker}
        <div class="worker-card">
          <div class="worker-head">
            <span class={`health-dot ${state.worker_health[worker.id] ? 'online' : 'offline'}`}></span>
            <strong>{worker.label}</strong>
            <span class={`worker-state ${state.worker_health[worker.id] ? 'online' : 'offline'}`}>
              {state.worker_health[worker.id] ? 'Online' : 'Offline'}
            </span>
          </div>
          <input
            type="url"
            aria-label={`${worker.label} URL`}
            value={form.workers[worker.id] ?? ''}
            oninput={(event) =>
              (form.workers = { ...form.workers, [worker.id]: event.currentTarget.value })}
          />
        </div>
      {/each}
    </div>
  </section>

  <section class="panel">
    <div class="panel-head">
      <div>
        <h3>Jellyfin</h3>
        <p class="section-help">
          Browse Jellyfin libraries for sources and deliver completed full-run outputs beside the
          original media file as a new version.
        </p>
      </div>
    </div>
    <div class="form-grid">
      <label class="field">
        <span class="option-label">Jellyfin URL</span>
        <input
          type="url"
          placeholder="http://jellyfin.example:8096"
          bind:value={form.jellyfin.url}
          oninput={jellyfinUrlEdited}
          disabled={saving}
        />
        <span class="option-help">
          Base URL of the Jellyfin server. Leave blank to disable Jellyfin integration.
        </span>
      </label>
      <label class="field">
        <span class="option-label">API key</span>
        <input
          type="password"
          autocomplete="new-password"
          placeholder={state.jellyfin.api_key_set
            ? 'Saved — leave blank to keep'
            : 'Jellyfin API key'}
          bind:value={form.jellyfin.api_key}
          oninput={jellyfinKeyEdited}
          disabled={saving}
        />
        <span class="option-help">
          Used for browsing, source downloads and the Enhancia plugin delivery endpoint. Stored
          server-side and not returned to the browser after saving.
        </span>
      </label>
    </div>
    {#if state.jellyfin.api_key_set}
      <label class="checkbox-field">
        <input type="checkbox" bind:checked={clearJellyfinKey} disabled={saving} />
        Remove saved API key on save
      </label>
    {/if}
    <div class="actions-row jellyfin-test-row">
      <button
        type="button"
        class="secondary"
        disabled={saving ||
          jellyfinTesting ||
          (clearJellyfinKey && !form.jellyfin.api_key.trim())}
        onclick={testJellyfin}
      >
        {jellyfinTesting ? 'Testing…' : 'Test connection'}
      </button>
      {#if jellyfinTestMessage}
        <p class="success small">{jellyfinTestMessage}</p>
      {/if}
      {#if jellyfinTestError}
        <p class="error small">{jellyfinTestError}</p>
      {/if}
    </div>
    <p class="muted small jellyfin-plugin-note">
      Delivering results back to Jellyfin requires the native Enhancia Jellyfin plugin (12.4)
      installed on the Jellyfin server. Sources and previews work without the plugin.
    </p>
  </section>

  <section class="panel">
    <div class="panel-head">
      <div>
        <h3>Inter-stage delay</h3>
        <p class="section-help">Pause between stages of the same full-run job.</p>
      </div>
    </div>
    <div class="form-grid">
      <label class="field">
        <span class="option-label">Inter-stage delay (seconds)</span>
        <input type="number" min="0" step="1" bind:value={form.inter_stage_delay_seconds} />
        <span class="option-help">Wait after a stage completes before submitting the next stage.</span>
      </label>
    </div>
  </section>

  <section class="panel">
    <div class="panel-head">
      <div>
        <h3>Time windows</h3>
        <p class="section-help">
          Limits normal-queue stages only. Priority jobs and preview renders always bypass the schedule.
        </p>
      </div>
    </div>

    <div class={`schedule-summary ${scheduleSummary.tone}`}>
      <strong>{scheduleSummary.label}</strong>
      <span>{scheduleSummary.detail}</span>
    </div>

    <div class="form-grid schedule-controls">
      <label class="checkbox-field schedule-enable">
        <input type="checkbox" bind:checked={form.schedule_enabled} />
        Enable time-window schedule
      </label>
      {#if form.schedule_enabled}
        <label class="field">
          <span class="option-label">Timezone</span>
          <input type="text" list="timezone-options" bind:value={form.timezone} />
          <datalist id="timezone-options">
            {#each commonZones as zone}<option value={zone}></option>{/each}
          </datalist>
          <span class="option-help">IANA timezone used for all window and date rules.</span>
        </label>
      {/if}
    </div>

    {#if form.schedule_enabled}
      <div class="window-section">
        <div class="subsection-head">
          <div>
            <h4>Weekly windows</h4>
            <p class="section-help">Recurring ranges in local time. End before start crosses midnight.</p>
          </div>
          {#if form.weekly_windows.length > 0}
            <span class="count">{form.weekly_windows.length}</span>
          {/if}
        </div>
        {#if form.weekly_windows.length === 0}
          <div class="empty-state compact">
            <strong>No weekly windows defined.</strong>
            <p>Add a recurring window or leave the schedule disabled.</p>
          </div>
        {/if}
        {#each form.weekly_windows as entry, index (entry)}
          <div class="window-row">
            <div class="day-picks" role="group" aria-label={`Weekly window ${index + 1} days`}>
              {#each DAY_LABELS as label, dayIndex}
                <label class="day-pick">
                  <input type="checkbox" bind:group={entry.days} value={dayIndex} />
                  <span>{label}</span>
                </label>
              {/each}
            </div>
            <div class="window-times">
              <label class="time-field">
                <span>From</span>
                <input type="time" bind:value={entry.start} />
              </label>
              <span class="time-sep">→</span>
              <label class="time-field">
                <span>To</span>
                <input type="time" bind:value={entry.end} />
              </label>
            </div>
            <button
              type="button"
              class="icon-button danger"
              title="Remove window"
              aria-label={`Remove weekly window ${index + 1}`}
              onclick={() => removeWeeklyWindow(index)}
            >
              ✕
            </button>
          </div>
        {/each}
        <div class="actions-row window-actions">
          <button type="button" class="secondary" onclick={addWeeklyWindow}>+ Add weekly window</button>
        </div>
      </div>

      <div class="window-section">
        <div class="subsection-head">
          <div>
            <h4>Skip dates</h4>
            <p class="section-help">No normal-queue jobs on these calendar dates, in the timezone above.</p>
          </div>
        </div>
        <label class="field">
          <input
            type="text"
            aria-label="Skip dates"
            placeholder="YYYY-MM-DD, YYYY-MM-DD"
            bind:value={skipText}
          />
          <span class="option-help">Comma- or space-separated dates.</span>
        </label>
      </div>

      <div class="window-section">
        <div class="subsection-head">
          <div>
            <h4>One-off windows</h4>
            <p class="section-help">One-off windows for a single date; end before start crosses midnight.</p>
          </div>
          {#if form.extra_windows.length > 0}
            <span class="count">{form.extra_windows.length}</span>
          {/if}
        </div>
        {#if form.extra_windows.length === 0}
          <div class="empty-state compact">
            <strong>No one-off windows defined.</strong>
            <p>Add a one-off window for a specific date.</p>
          </div>
        {/if}
        {#each form.extra_windows as entry, index (entry)}
          <div class="window-row">
            <label class="time-field date-field">
              <span>Date</span>
              <input type="date" bind:value={entry.date} />
            </label>
            <div class="window-times">
              <label class="time-field">
                <span>From</span>
                <input type="time" bind:value={entry.start} />
              </label>
              <span class="time-sep">→</span>
              <label class="time-field">
                <span>To</span>
                <input type="time" bind:value={entry.end} />
              </label>
            </div>
            <button
              type="button"
              class="icon-button danger"
              title="Remove one-off window"
              aria-label={`Remove one-off window ${index + 1}`}
              onclick={() => removeExtraWindow(index)}
            >
              ✕
            </button>
          </div>
        {/each}
        <div class="actions-row window-actions">
          <button type="button" class="secondary" onclick={addExtraWindow}>+ Add one-off window</button>
        </div>
      </div>
    {:else}
      <p class="muted small">
        Enable the schedule to configure timezone, weekly windows, skip dates and one-off windows.
      </p>
    {/if}
  </section>

  <div class="settings-save-bar" class:dirty>
    <div class="save-feedback">
      {#if error}
        <p class="error">{error}</p>
      {:else if dirty}
        <span class="save-state dirty"><span class="unsaved-dot"></span>Unsaved changes</span>
      {:else if message}
        <p class="success">{message}</p>
      {:else}
        <span class="save-state">All changes saved</span>
      {/if}
    </div>
    <div class="actions-row">
      <button type="button" class="secondary" disabled={saving || !dirty} onclick={reset}>Reset</button>
      <button type="button" class="primary" disabled={saving} onclick={save}>
        {saving ? 'Saving…' : 'Save settings'}
      </button>
    </div>
  </div>
</fieldset>

<style>
  .settings-form {
    gap: 1rem;
  }

  .worker-state {
    margin-left: auto;
    font-size: 0.72rem;
    font-weight: 600;
    letter-spacing: 0.02em;
    color: var(--text-muted);
  }

  .worker-state.online {
    color: var(--success);
  }

  .worker-card input {
    min-height: 34px;
    font-size: 0.82rem;
  }

  .schedule-summary.open {
    color: #9ae2c0;
  }

  .schedule-summary.warn {
    color: #f0c98a;
  }

  .schedule-summary {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 0.25rem 0.6rem;
    padding: 0.55rem 0.7rem;
    border: 1px solid var(--border-soft);
    border-radius: var(--radius-sm);
    background: var(--surface-inset);
    color: var(--text-muted);
    font-size: 0.82rem;
  }

  .schedule-summary strong {
    color: currentColor;
    font-size: 0.8rem;
  }

  .schedule-summary.off strong {
    color: #cbd5e1;
  }

  .schedule-controls {
    margin-top: 0.1rem;
    align-items: end;
  }

  .schedule-enable {
    min-height: 36px;
    padding-bottom: 0.35rem;
  }

  .window-section {
    display: flex;
    flex-direction: column;
    gap: 0.55rem;
    padding-top: 0.85rem;
    border-top: 1px solid var(--border-soft);
  }

  .subsection-head {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 0.75rem;
  }

  .subsection-head h4 {
    margin: 0;
    color: #b9c5d4;
  }

  .window-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.55rem 0.75rem;
    margin-bottom: 0;
    padding: 0.6rem;
    background: var(--surface-inset);
    border-color: var(--border-soft);
  }

  .day-picks {
    display: grid;
    grid-template-columns: repeat(7, minmax(38px, 1fr));
    gap: 0.2rem;
    flex: 1 1 320px;
    max-width: 420px;
  }

  .day-pick {
    position: relative;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-height: 30px;
    padding: 0.15rem 0.25rem;
    border: 1px solid var(--border-soft);
    border-radius: var(--radius-xs);
    background: rgba(255, 255, 255, 0.015);
    color: var(--text-muted);
    font-size: 0.73rem;
    font-weight: 600;
    cursor: pointer;
    user-select: none;
    transition:
      background 0.12s,
      border-color 0.12s,
      color 0.12s;
  }

  .day-pick input {
    position: absolute;
    opacity: 0;
    pointer-events: none;
  }

  .day-pick:has(input:checked) {
    background: var(--accent-soft);
    border-color: rgba(105, 167, 255, 0.35);
    color: #dbeaff;
  }

  .day-pick:has(input:focus-visible) {
    box-shadow: var(--focus-ring);
    border-color: var(--accent);
  }

  .window-times {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    flex: 0 1 auto;
  }

  .time-field {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    color: var(--text-muted);
    font-size: 0.76rem;
    white-space: nowrap;
  }

  .time-field input {
    min-height: 32px;
    width: 7.2rem;
    padding: 0.25rem 0.45rem;
    font-size: 0.82rem;
  }

  .date-field input {
    width: 9rem;
  }

  .time-sep {
    color: var(--text-muted);
    font-size: 0.78rem;
  }

  .window-row > button {
    margin-left: auto;
  }

  .window-actions {
    margin-top: 0;
  }

  .window-actions button {
    border-style: dashed;
    color: #cbd5e1;
  }

  .settings-save-bar {
    position: sticky;
    bottom: 0.75rem;
    z-index: 10;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.65rem 1rem;
    padding: 0.7rem 0.85rem;
    background: rgba(20, 26, 34, 0.94);
    backdrop-filter: blur(8px);
    border: 1px solid var(--border-soft);
    border-radius: var(--radius);
    box-shadow: 0 10px 30px rgba(0, 0, 0, 0.35);
  }

  .settings-save-bar.dirty {
    border-color: rgba(105, 167, 255, 0.32);
  }

  .settings-save-bar .actions-row {
    margin-top: 0;
  }

  .save-feedback :global(.error),
  .save-feedback :global(.success) {
    margin: 0;
  }

  .save-state {
    display: inline-flex;
    align-items: center;
    gap: 0.45rem;
    color: var(--text-muted);
    font-size: 0.8rem;
  }

  .save-state.dirty {
    color: #dbeaff;
  }

  .unsaved-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--accent);
    box-shadow: 0 0 7px rgba(105, 167, 255, 0.55);
  }

  @media (max-width: 640px) {
    .window-row > button {
      margin-left: 0;
    }

    .window-times {
      flex-wrap: wrap;
    }
  }

  .jellyfin-test-row {
    align-items: center;
    margin-top: 0.65rem;
  }

  .jellyfin-test-row p {
    margin: 0;
    flex: 1 1 220px;
  }

  .jellyfin-plugin-note {
    margin: 0.55rem 0 0;
  }
</style>
