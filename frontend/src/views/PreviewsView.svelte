<script lang="ts">
  import { api, cleanStages } from '../lib/api';
  import CandidateEditor from '../lib/components/CandidateEditor.svelte';
  import LibraryPicker from '../lib/components/LibraryPicker.svelte';
  import { basename, formatClock, statusLabel } from '../lib/format';
  import { openCompare } from '../lib/stores';
  import type {
    AppState,
    CandidateDraft,
    Item,
    LibraryEntry,
    PreviewSession,
    StageSpec,
  } from '../lib/types';

  export let state: AppState;

  let selectedId: string | null = null;
  let sourceRel = '';
  let timestamp = 0;
  let duration = 5;
  let draftKey = 0;
  let candidates: CandidateDraft[] = [blankCandidate(0)];
  let error = '';
  let message = '';
  let submitting = false;
  let leftPick = '__original__';
  let rightPick = '';
  let extraCandidate: CandidateDraft = blankExtraCandidate();
  let extraError = '';
  let addingExtra = false;
  let pendingSessionId: string | null = null;
  let deletedSessionIds = new Set<string>();
  let anyLeft = '';
  let anyRight = '';

  interface CompareEntry {
    key: string;
    relpath: string;
    label: string;
    offset: number;
  }

  $: sessions = state.preview_sessions;
  $: liveSessions = sessions.filter((session) => !deletedSessionIds.has(session.id));
  $: if (
    pendingSessionId &&
    (selectedId === null || selectedId === pendingSessionId) &&
    liveSessions.some((session) => session.id === pendingSessionId)
  ) {
    selectedId = pendingSessionId;
    pendingSessionId = null;
  }
  $: if (selectedId && selectedId !== pendingSessionId && !liveSessions.some((session) => session.id === selectedId)) {
    selectedId = null;
  }
  $: if (!selectedId && !pendingSessionId && liveSessions.length > 0) selectedId = liveSessions[0].id;
  $: selectedSession = liveSessions.find((session) => session.id === selectedId) ?? null;
  $: sessionItems = selectedSession
    ? selectedSession.candidates
        .map((candidate) => state.items.find((item) => item.id === candidate.item_id))
        .filter((item): item is Item => Boolean(item))
    : [];
  $: availableKeys = ['__original__', ...sessionItems.filter((i) => i.status === 'completed').map((i) => i.id)];
  $: if (selectedSession && !availableKeys.includes(leftPick)) leftPick = '__original__';
  $: if (selectedSession && !availableKeys.includes(rightPick)) {
    rightPick = sessionItems.find((i) => i.status === 'completed')?.id ?? '';
  }
  $: if (extraCandidate.mode === 'template' && !extraCandidate.pipeline_id && state.pipelines.length > 0) {
    extraCandidate.pipeline_id = state.pipelines[0].id;
  }
  $: compareEntries = buildCompareEntries(state);

  function blankCandidate(index: number): CandidateDraft {
    return {
      key: ++draftKey,
      label: `Config ${index + 1}`,
      mode: 'template',
      pipeline_id: state.pipelines[0]?.id ?? '',
      stages: [],
    };
  }

  function blankCustomStages(): StageSpec[] {
    const schema = state.workers.find((worker) => worker.id === 'realviformer')?.schema;
    const options: Record<string, unknown> = {};
    for (const option of schema?.options ?? []) {
      if (option.has_default) options[option.key] = structuredClone(option.default);
    }
    return [
      {
        worker: (schema?.id ?? 'realviformer') as StageSpec['worker'],
        options,
        window_restricted: schema?.default_window_restricted ?? true,
      },
    ];
  }

  function blankExtraCandidate(): CandidateDraft {
    return {
      key: ++draftKey,
      label: 'Extra configuration',
      mode: 'template',
      pipeline_id: state.pipelines[0]?.id ?? '',
      stages: [],
    };
  }

  function addCandidate(mode: 'template' | 'custom') {
    const draft = blankCandidate(candidates.length);
    draft.mode = mode;
    if (mode === 'custom') draft.stages = blankCustomStages();
    candidates = [...candidates, draft];
  }

  function removeCandidate(index: number) {
    candidates = candidates.filter((_, i) => i !== index);
  }

  function pickSource(entry: LibraryEntry) {
    sourceRel = entry.relpath;
    error = '';
  }

  function candidatePayload(candidate: CandidateDraft, fallbackLabel: string) {
    const label = candidate.label.trim() || fallbackLabel;
    if (candidate.mode === 'template') return { label, pipeline_id: candidate.pipeline_id };
    return { label, stages: cleanStages(candidate.stages) as StageSpec[] };
  }

  function payloadCandidates() {
    return candidates.map((candidate, index) =>
      candidatePayload(candidate, `Config ${index + 1}`),
    );
  }

  async function createSession() {
    error = '';
    message = '';
    if (!sourceRel) {
      error = 'Select a library source file first.';
      return;
    }
    if (candidates.length === 0) {
      error = 'Add at least one candidate configuration.';
      return;
    }
    submitting = true;
    try {
      const session = (await api.createPreviewSession({
        source_relpath: sourceRel,
        timestamp: Number(timestamp) || 0,
        duration: Number(duration) || 5,
        candidates: payloadCandidates(),
      })) as PreviewSession;
      pendingSessionId = session.id;
      selectedId = session.id;
      message = 'Preview session created. The clip will be prepared, then candidates render in order.';
      candidates = [blankCandidate(0)];
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    } finally {
      submitting = false;
    }
  }

  async function deleteSession(session: PreviewSession) {
    if (!confirm(`Delete preview session for "${session.source_relpath}" and all its preview files?`)) return;
    error = '';
    try {
      await api.deletePreviewSession(session.id);
      deletedSessionIds = new Set([...deletedSessionIds, session.id]);
      selectedId = null;
      pendingSessionId = null;
      message = 'Preview session deleted.';
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    }
  }

  async function cancelRender(item: Item) {
    error = '';
    try {
      await api.itemAction(item.id, 'cancel');
    } catch (exc) {
      error = exc instanceof Error ? exc.message : String(exc);
    }
  }

  async function addExtraCandidate() {
    if (!selectedSession || addingExtra) return;
    extraError = '';
    if (extraCandidate.mode === 'template' && !extraCandidate.pipeline_id) {
      extraError = 'Choose a pipeline template.';
      return;
    }
    addingExtra = true;
    try {
      await api.addPreviewCandidate(
        selectedSession.id,
        candidatePayload(extraCandidate, 'Extra configuration'),
      );
      extraCandidate = blankExtraCandidate();
    } catch (exc) {
      extraError = exc instanceof Error ? exc.message : String(exc);
    } finally {
      addingExtra = false;
    }
  }

  function buildCompareEntries(current: AppState): CompareEntry[] {
    const entries: CompareEntry[] = [];
    const seen = new Set<string>();
    const add = (relpath: string, label: string, offset: number) => {
      const key = `${relpath}|${offset}`;
      if (!relpath || seen.has(key)) return;
      seen.add(key);
      entries.push({ key, relpath, label, offset });
    };
    for (const session of current.preview_sessions) {
      add(
        session.source_relpath,
        `Source @ ${formatClock(session.timestamp)} — ${basename(session.source_relpath)}`,
        session.timestamp,
      );
      for (const candidate of session.candidates) {
        const item = current.items.find((candidateItem) => candidateItem.id === candidate.item_id);
        if (item && item.status === 'completed') {
          add(item.output_relpath, `Preview: ${candidate.label}`, 0);
        }
      }
    }
    for (const item of current.items.filter((currentItem) => currentItem.kind === 'full')) {
      add(item.source_relpath, `Source — ${item.label}`, 0);
      if (item.status === 'completed') {
        add(
          item.output_relpath,
          `Output — ${item.label} (${item.pipeline_snapshot.name})`,
          0,
        );
      }
    }
    return entries;
  }

  function compareAny() {
    const left = compareEntries.find((entry) => entry.key === anyLeft);
    const right = compareEntries.find((entry) => entry.key === anyRight);
    if (!left || !right) return;
    if (left.key === right.key) {
      error = 'Choose two different videos to compare.';
      return;
    }
    error = '';
    openCompare({
      left: left.relpath,
      right: right.relpath,
      leftLabel: left.label,
      rightLabel: right.label,
      leftOffset: left.offset,
      rightOffset: right.offset,
    });
  }

  function resolvePick(key: string): { relpath: string; label: string; offset: number } | null {
    if (!selectedSession) return null;
    if (key === '__original__') {
      return {
        relpath: selectedSession.source_relpath,
        label: 'Original',
        offset: selectedSession.timestamp,
      };
    }
    const item = sessionItems.find((candidateItem) => candidateItem.id === key);
    if (!item || item.status !== 'completed') return null;
    return { relpath: item.output_relpath, label: item.label, offset: 0 };
  }

  function comparePicks() {
    const left = resolvePick(leftPick);
    const right = resolvePick(rightPick);
    if (!left || !right) return;
    if (left.relpath === right.relpath) {
      error = 'Choose two different videos to compare.';
      return;
    }
    error = '';
    openCompare({
      left: left.relpath,
      right: right.relpath,
      leftLabel: left.label,
      rightLabel: right.label,
      leftOffset: left.offset,
      rightOffset: right.offset,
    });
  }
</script>

<div class="page previews-layout">
  <div class="previews-main">
    <section class="panel">
      <h2>Preview sessions</h2>
      <p class="muted small">
        Compare configurations on a short clip before committing to a full run. Preview renders
        preempt full-run jobs and ignore time windows. Clips are 1–30 seconds.
      </p>
      {#if error}<p class="error">{error}</p>{/if}
      {#if message}<p class="success">{message}</p>{/if}

      <div class="form-grid">
        <div class="field">
          <span class="option-label">Source</span>
          <code class="readonly-value">{sourceRel || 'none selected'}</code>
        </div>
        <label class="field">
          <span class="option-label">Start timestamp (seconds)</span>
          <input type="number" min="0" step="0.1" bind:value={timestamp} />
        </label>
        <label class="field">
          <span class="option-label">Clip duration (seconds, max 30)</span>
          <input type="number" min="0.1" max="30" step="0.1" bind:value={duration} />
        </label>
      </div>
      <details class="library-details">
        <summary>Browse library for source file</summary>
        <LibraryPicker onSelect={pickSource} selectedPath={sourceRel || null} />
      </details>

      <h3>Candidate configurations</h3>
      {#each candidates as candidate, index (candidate.key)}
        <CandidateEditor
          {candidate}
          {state}
          {index}
          disabled={submitting}
          onRemove={() => removeCandidate(index)}
        />
      {/each}
      <div class="actions-row">
        <button type="button" class="secondary" disabled={submitting} onclick={() => addCandidate('template')}>
          + Template candidate
        </button>
        <button type="button" class="secondary" disabled={submitting} onclick={() => addCandidate('custom')}>
          + Custom candidate
        </button>
        <button type="button" class="primary" disabled={submitting} onclick={createSession}>
          {submitting ? 'Creating…' : 'Create preview session'}
        </button>
      </div>
    </section>

    {#if selectedSession}
      <section class="panel">
        <div class="panel-head">
          <h2>Session: {basename(selectedSession.source_relpath)}</h2>
          <button type="button" class="danger" onclick={() => deleteSession(selectedSession)}>
            Delete session
          </button>
        </div>
        <div class="detail-grid">
          <div><span class="detail-label">Source</span><code>{selectedSession.source_relpath}</code></div>
          <div><span class="detail-label">Timestamp</span>{formatClock(selectedSession.timestamp)}</div>
          <div><span class="detail-label">Duration</span>{selectedSession.duration}s</div>
          <div>
            <span class="detail-label">Clip</span>
            {#if selectedSession.clip_status === 'ready'}
              <span class="badge status-completed">ready</span>
            {:else if selectedSession.clip_status === 'failed'}
              <span class="badge status-failed">failed</span>
            {:else}
              <span class="badge status-running">{selectedSession.clip_status}…</span>
            {/if}
          </div>
        </div>
        {#if selectedSession.clip_error}<p class="error">{selectedSession.clip_error}</p>{/if}

        <h3>Renders</h3>
        {#if sessionItems.length === 0}
          <p class="muted">No candidates.</p>
        {/if}
        <div class="preview-renders">
          {#each selectedSession.candidates as candidate}
            {@const item = state.items.find((candidateItem) => candidateItem.id === candidate.item_id)}
            {#if item}
              <div class="preview-render-row">
                <div class="render-main">
                  <strong>{candidate.label}</strong>
                  <span class={`badge status-${item.status}`}>{statusLabel(item.status)}</span>
                  {#if item.wait_reason}<span class="wait-reason">{item.wait_reason}</span>{/if}
                  <span class="muted small">{item.pipeline_snapshot.stages.map((s) => s.worker).join(' → ')}</span>
                </div>
                <div class="progress-track">
                  <div class="progress-fill" style={`width: ${item.percent}%`}></div>
                </div>
                {#if item.error}<p class="error small">{item.error}</p>{/if}
                {#if item.status === 'completed'}
                  <code class="small">{item.output_relpath}</code>
                {/if}
                {#if item.can_cancel}
                  <div class="card-actions">
                    <button type="button" class="danger small" onclick={() => cancelRender(item)}>Cancel render</button>
                  </div>
                {/if}
              </div>
            {/if}
          {/each}
        </div>

        <h3>Compare</h3>
        <div class="compare-picker">
          <label class="field">
            <span class="option-label">Left</span>
            <select bind:value={leftPick}>
              <option value="__original__">Original ({basename(selectedSession.source_relpath)})</option>
              {#each sessionItems.filter((item) => item.status === 'completed') as item}
                <option value={item.id}>{item.label}</option>
              {/each}
            </select>
          </label>
          <label class="field">
            <span class="option-label">Right</span>
            <select bind:value={rightPick}>
              <option value="">— choose —</option>
              <option value="__original__">Original ({basename(selectedSession.source_relpath)})</option>
              {#each sessionItems.filter((item) => item.status === 'completed') as item}
                <option value={item.id}>{item.label}</option>
              {/each}
            </select>
          </label>
          <button type="button" class="primary" disabled={!rightPick} onclick={comparePicks}>Compare</button>
        </div>

        <div class="add-candidate-row">
          <h4>Add another candidate</h4>
          <CandidateEditor
            candidate={extraCandidate}
            {state}
            index={selectedSession.candidates.length}
            disabled={addingExtra}
            onRemove={() => (extraCandidate = blankExtraCandidate())}
          />
          <div class="actions-row">
            <button type="button" class="secondary" disabled={addingExtra} onclick={addExtraCandidate}>
              {addingExtra ? 'Adding…' : 'Add candidate'}
            </button>
          </div>
          {#if extraError}<p class="error small">{extraError}</p>{/if}
        </div>
      </section>
    {:else}
      <section class="panel">
        <p class="muted">Create a preview session or select an existing one to see renders and compare.</p>
      </section>
    {/if}

    <section class="panel">
      <h3>Compare any two available videos</h3>
      <p class="muted small">
        Compare preview renders, source files and completed full-run outputs across sessions.
      </p>
      {#if compareEntries.length < 2}
        <p class="muted small">Complete at least two videos to enable this comparison.</p>
      {/if}
      <div class="compare-picker">
        <label class="field">
          <span class="option-label">Left video</span>
          <select bind:value={anyLeft}>
            <option value="">— choose —</option>
            {#each compareEntries as entry}
              <option value={entry.key}>{entry.label}</option>
            {/each}
          </select>
        </label>
        <label class="field">
          <span class="option-label">Right video</span>
          <select bind:value={anyRight}>
            <option value="">— choose —</option>
            {#each compareEntries as entry}
              <option value={entry.key}>{entry.label}</option>
            {/each}
          </select>
        </label>
        <button type="button" class="primary" disabled={!anyLeft || !anyRight} onclick={compareAny}>
          Compare
        </button>
      </div>
    </section>
  </div>

  <aside class="panel preview-sessions-panel">
    <h2>Sessions</h2>
    {#if liveSessions.length === 0}
      <p class="muted small">No preview sessions yet.</p>
    {/if}
    <div class="side-list">
      {#each liveSessions as session}
        <button
          type="button"
          class="side-item"
          class:active={selectedId === session.id}
          onclick={() => {
            pendingSessionId = null;
            selectedId = session.id;
          }}
        >
          <strong>{basename(session.source_relpath)}</strong>
          <span class="muted small">
            @ {formatClock(session.timestamp)} · {session.duration}s · {session.candidates.length} candidate{session.candidates.length === 1 ? '' : 's'}
          </span>
          <span class="muted small">clip: {session.clip_status}</span>
        </button>
      {/each}
    </div>
  </aside>
</div>
