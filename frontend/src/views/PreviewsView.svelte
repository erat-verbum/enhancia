<script lang="ts">
  import { onDestroy } from 'svelte';
  import { get } from 'svelte/store';
  import { api, cleanStages } from '../lib/api';
  import { buildCompareOptions, pipelineDisplayName } from '../lib/compare';
  import CandidateEditor from '../lib/components/CandidateEditor.svelte';
  import WorkRow from '../lib/components/WorkRow.svelte';
  import { basename, formatClock, isTerminal, statusLabel } from '../lib/format';
  import { navigate, route } from '../lib/router';
  import { openCompare, pendingPreviewSession } from '../lib/stores';
  import type {
    ActionMenuItem,
    AppState,
    CandidateDraft,
    Item,
    PreviewSession,
    StageSpec,
  } from '../lib/types';

  export let state: AppState;

  let error = '';
  let message = '';
  let pendingSessionId: string | null = null;
  let lastPending: string | null = null;
  let deletedSessionIds = new Set<string>();
  let draftKey = 0;
  let extraCandidate: CandidateDraft = blankExtraCandidate();
  let extraError = '';
  let addingExtra = false;
  let viewerKey: string | null = null;
  let viewerUserPicked = false;
  let currentSessionId: string | null = null;
  let viewerProxyUrl = '';
  let viewerLoading = false;
  let viewerError = '';
  let viewerLoadSeq = 0;
  let loadedViewerKey = '';

  $: sessions = state.preview_sessions;
  $: liveSessions = sessions.filter((session) => !deletedSessionIds.has(session.id));
  $: liveIds = liveSessions.map((session) => session.id).join('|');
  $: if ($pendingPreviewSession) {
    if ($pendingPreviewSession !== lastPending) {
      lastPending = $pendingPreviewSession;
      pendingSessionId = $pendingPreviewSession;
      message = 'Preview session created.';
    }
  }
  $: if (pendingSessionId && liveIds.split('|').includes(pendingSessionId)) {
    pendingSessionId = null;
    lastPending = null;
    pendingPreviewSession.set(null);
  }
  $: routeView = $route.view;
  $: routeMedia = $route.mediaTab;
  $: routeSession = routeView === 'media' && routeMedia === 'review' ? $route.previewSession : null;
  $: if (routeView === 'media' && routeMedia === 'review') {
    syncRouteSelection(routeSession, $pendingPreviewSession);
  }
  $: selectedSession = chooseSession(liveSessions, routeSession, $pendingPreviewSession);
  $: sessionItems = selectedSession
    ? selectedSession.candidates
        .map((candidate) => state.items.find((item) => item.id === candidate.item_id))
        .filter((item): item is Item => Boolean(item))
    : [];
  $: completedItems = sessionItems.filter((item) => item.status === 'completed');
  $: compareEntries = buildCompareOptions(state);

  $: if (!selectedSession) {
    if (currentSessionId !== null) {
      currentSessionId = null;
      viewerKey = null;
      viewerUserPicked = false;
    }
  } else {
    if (selectedSession.id !== currentSessionId) {
      currentSessionId = selectedSession.id;
      viewerUserPicked = false;
      viewerKey = null;
    }
    if (
      viewerKey === null ||
      (viewerKey !== '__original__' && !sessionItems.some((item) => item.id === viewerKey))
    ) {
      viewerKey = completedItems[0]?.id ?? '__original__';
    } else if (!viewerUserPicked && viewerKey === '__original__' && completedItems.length > 0) {
      viewerKey = completedItems[0].id;
    }
  }

  $: viewerItem =
    viewerKey && viewerKey !== '__original__'
      ? (sessionItems.find((item) => item.id === viewerKey) ?? null)
      : null;
  $: viewerIsOriginal = viewerKey === '__original__';
  $: viewerPath = !selectedSession
    ? ''
    : viewerIsOriginal
      ? selectedSession.source_relpath
      : viewerItem?.status === 'completed'
        ? viewerItem.output_relpath
        : '';
  $: viewerOffset = selectedSession && viewerIsOriginal ? selectedSession.timestamp : 0;
  $: viewerDuration = selectedSession ? selectedSession.duration : 0;
  $: viewerRequestKey =
    selectedSession && viewerKey
      ? `${selectedSession.id}|${viewerKey}|${viewerPath}|${viewerPath ? viewerOffset : 0}|${
          viewerPath ? viewerDuration : 0
        }`
      : '';
  $: if (viewerRequestKey !== loadedViewerKey) {
    loadedViewerKey = viewerRequestKey;
    void loadViewerProxy(viewerPath, viewerOffset, viewerDuration);
  }

  onDestroy(() => {
    viewerLoadSeq += 1;
  });

  function chooseSession(
    list: PreviewSession[],
    requestedId: string | null,
    pendingId: string | null,
  ): PreviewSession | null {
    if (requestedId) {
      const requested = list.find((session) => session.id === requestedId);
      if (requested) return requested;
      if (requestedId === pendingId || requestedId === pendingSessionId) return list[0] ?? null;
    }
    return list[0] ?? null;
  }

  function syncRouteSelection(requestedId: string | null, pendingId: string | null) {
    const ids = liveSessions.map((session) => session.id);
    if (
      requestedId &&
      (ids.includes(requestedId) ||
        requestedId === pendingId ||
        requestedId === pendingSessionId)
    ) {
      return;
    }
    queueMicrotask(() => {
      const current = get(route);
      if (current.view !== 'media' || current.mediaTab !== 'review') return;
      const freshIds = liveSessions.map((session) => session.id);
      const currentId = current.previewSession;
      if (
        currentId &&
        (freshIds.includes(currentId) ||
          currentId === pendingId ||
          currentId === pendingSessionId)
      ) {
        return;
      }
      const target = freshIds[0] ?? null;
      if (currentId !== target) {
        navigate({ previewSession: target }, { replace: true });
      }
    });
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

  function openComposer() {
    error = '';
    message = '';
    navigate({
      view: 'media',
      mediaTab: 'review',
      previewNew: true,
      previewSource: null,
      newJob: false,
      jobSource: null,
      compare: null,
      itemId: null,
    });
  }

  function candidatePayload(candidate: CandidateDraft, fallbackLabel: string) {
    const label = candidate.label.trim() || fallbackLabel;
    if (candidate.mode === 'template') return { label, pipeline_id: candidate.pipeline_id };
    return { label, stages: cleanStages(candidate.stages) as StageSpec[] };
  }

  function selectSession(session: PreviewSession) {
    navigate({ previewSession: session.id });
  }

  function selectSessionById(id: string) {
    if (!id || id === selectedSession?.id) return;
    navigate({ previewSession: id });
  }

  async function deleteSession(session: PreviewSession) {
    if (!confirm(`Delete preview session for "${session.source_relpath}" and all its preview files?`)) return;
    error = '';
    try {
      await api.deletePreviewSession(session.id);
      const nextDeleted = new Set([...deletedSessionIds, session.id]);
      deletedSessionIds = nextDeleted;
      if (pendingSessionId === session.id) {
        pendingSessionId = null;
        lastPending = null;
        pendingPreviewSession.set(null);
      }
      const remaining = state.preview_sessions.filter((entry) => !nextDeleted.has(entry.id));
      const next = remaining[0] ?? null;
      if ($route.previewSession === session.id) {
        navigate({ previewSession: next?.id ?? null }, { replace: true });
      }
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

  function candidateMenu(item: Item): ActionMenuItem[] {
    const menu: ActionMenuItem[] = [];
    if (item.can_cancel) {
      menu.push({
        label: 'Cancel render',
        danger: true,
        onSelect: () => cancelRender(item),
      });
    }
    return menu;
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

  function selectViewer(key: string) {
    viewerKey = key;
    viewerUserPicked = true;
  }

  async function loadViewerProxy(path: string, offset: number, duration: number) {
    const seq = ++viewerLoadSeq;
    viewerError = '';
    if (!path) {
      viewerProxyUrl = '';
      viewerLoading = false;
      return;
    }
    viewerLoading = true;
    viewerProxyUrl = '';
    try {
      const info = await api.createSourceProxy(path, offset, duration);
      if (seq !== viewerLoadSeq) return;
      viewerProxyUrl = info.url;
      viewerLoading = false;
    } catch (exc) {
      if (seq !== viewerLoadSeq) return;
      viewerLoading = false;
      viewerError = exc instanceof Error ? exc.message : String(exc);
    }
  }

  function compareCurrent() {
    if (!selectedSession) return;
    error = '';
    const original = {
      relpath: selectedSession.source_relpath,
      label: `Original (${basename(selectedSession.source_relpath)})`,
      offset: selectedSession.timestamp,
    };
    const candidate =
      viewerItem && viewerItem.status === 'completed'
        ? viewerItem
        : completedItems[0] ?? null;
    if (candidate && candidate.output_relpath && candidate.output_relpath !== original.relpath) {
      openCompare({
        left: original.relpath,
        right: candidate.output_relpath,
        leftLabel: original.label,
        rightLabel: `${candidate.label} — ${pipelineDisplayName(candidate)}`,
        leftOffset: original.offset,
        rightOffset: 0,
      });
      return;
    }
    const current =
      viewerPath && !viewerIsOriginal && viewerItem
        ? {
            relpath: viewerPath,
            label: `${viewerItem.label} — ${pipelineDisplayName(viewerItem)}`,
            offset: 0,
          }
        : original;
    const fallback = compareEntries.find((entry) => entry.relpath !== current.relpath);
    if (!fallback) {
      error = 'Complete a render or add another video before comparing.';
      return;
    }
    openCompare({
      left: current.relpath,
      right: fallback.relpath,
      leftLabel: current.label,
      rightLabel: fallback.label,
      leftOffset: current.offset,
      rightOffset: fallback.offset,
    });
  }

  function clipBadgeClass(status: PreviewSession['clip_status']): string {
    if (status === 'ready') return 'status-completed';
    if (status === 'failed') return 'status-failed';
    if (status === 'downloading' || status === 'preparing') return 'status-running';
    return 'status-queued';
  }

  function clipStatusText(session: PreviewSession): string {
    if (session.clip_status === 'downloading') {
      return `downloading ${Math.round(session.download_progress)}%`;
    }
    if (session.clip_status === 'download_pending') return 'download queued';
    if (session.clip_status === 'ready' || session.clip_status === 'failed') {
      return session.clip_status;
    }
    return `${statusLabel(session.clip_status)}…`;
  }

  function sessionOptionLabel(session: PreviewSession): string {
    return `${basename(session.source_relpath)} · ${clipStatusText(session)} · @ ${formatClock(
      session.timestamp,
    )} · ${session.duration}s · ${session.candidates.length} candidate${
      session.candidates.length === 1 ? '' : 's'
    }`;
  }
</script>

<div class="media-view review-view">
  {#if liveSessions.length > 0}
    <div class="review-toolbar">
      {#if liveSessions.length > 1}
        <label class="inline-field review-session-picker">
          Session
          <select
            value={selectedSession?.id ?? ''}
            onchange={(event) => selectSessionById(event.currentTarget.value)}
          >
            {#each liveSessions as session (session.id)}
              <option value={session.id}>{sessionOptionLabel(session)}</option>
            {/each}
          </select>
        </label>
      {:else}
        <span class="muted small">1 preview session</span>
      {/if}
      <button type="button" class="primary small" onclick={openComposer}>
        + New preview session
      </button>
    </div>
  {/if}

  {#if error}<p class="error">{error}</p>{/if}
  {#if message}<p class="success">{message}</p>{/if}

  {#if selectedSession}
    <section class="panel review-workspace">
      <div class="panel-head session-head">
        <div class="session-heading">
          <h3 class="truncate">{basename(selectedSession.source_relpath)}</h3>
          <span class={`badge ${clipBadgeClass(selectedSession.clip_status)}`}>
            {clipStatusText(selectedSession)}
          </span>
        </div>
        <button
          type="button"
          class="danger small"
          onclick={() => deleteSession(selectedSession)}
        >
          Delete session
        </button>
      </div>
      <div class="session-meta">
        <code class="truncate" title={selectedSession.source_relpath}>
          {selectedSession.source_relpath}
        </code>
        <span class="muted small clip-meta">
          clip @ {formatClock(selectedSession.timestamp)} · {selectedSession.duration}s
        </span>
      </div>
      {#if selectedSession.source_url}
        <div class="session-meta">
          <span class="detail-label">URL</span>
          <code class="truncate" title={selectedSession.source_url}>
            {selectedSession.source_url}
          </code>
        </div>
      {/if}
      {#if selectedSession.clip_status === 'downloading'}
        <div class="progress-track">
          <div
            class="progress-fill"
            style={`width: ${selectedSession.download_progress}%`}
          ></div>
        </div>
      {/if}
      {#if selectedSession.clip_error}<p class="error">{selectedSession.clip_error}</p>{/if}

      <div class="review-body">
        <div class="review-navigator">
          <div class="section-head">
            <h3>Candidates</h3>
            <span class="muted small">{sessionItems.length} configured</span>
          </div>
          <div class="review-list">
            <button
              type="button"
              class="review-original-row"
              class:active={viewerKey === '__original__'}
              onclick={() => selectViewer('__original__')}
            >
              <strong class="truncate">Original source</strong>
              <span class="muted small truncate">
                {formatClock(selectedSession.timestamp)} · {selectedSession.duration}s
              </span>
            </button>
            {#if sessionItems.length === 0}
              <div class="empty-state compact">
                <strong>No renders yet</strong>
                <p>Add a candidate configuration to render it in this session.</p>
              </div>
            {:else}
              {#each sessionItems as item (item.id)}
                <WorkRow
                  {item}
                  variant="candidate"
                  selected={viewerKey === item.id}
                  menuItems={candidateMenu(item)}
                  onSelect={() => selectViewer(item.id)}
                  onOpen={() => navigate({ itemId: item.id })}
                />
              {/each}
            {/if}
          </div>

          <details class="add-candidate-row">
            <summary>Add another candidate</summary>
            <div class="details-body">
              <CandidateEditor
                candidate={extraCandidate}
                {state}
                index={selectedSession.candidates.length}
                disabled={addingExtra}
                onRemove={() => (extraCandidate = blankExtraCandidate())}
              />
              <div class="actions-row">
                <button
                  type="button"
                  class="secondary"
                  disabled={addingExtra}
                  onclick={addExtraCandidate}
                >
                  {addingExtra ? 'Adding…' : 'Add candidate'}
                </button>
              </div>
              {#if extraError}<p class="error small">{extraError}</p>{/if}
            </div>
          </details>
        </div>

        <div class="review-stage">
          <div class="review-stage-head">
            <div class="review-stage-title">
              <strong>
                {viewerIsOriginal ? 'Original source' : viewerItem?.label ?? 'Select a render'}
              </strong>
              {#if viewerIsOriginal}
                <span class="muted small">
                  {formatClock(selectedSession.timestamp)} · {selectedSession.duration}s
                </span>
              {:else if viewerItem}
                <span class="muted small">
                  {statusLabel(viewerItem.status)} · {viewerItem.pipeline_snapshot.name}
                </span>
              {/if}
            </div>
            <button
              type="button"
              class="secondary small"
              disabled={viewerLoading || (!completedItems.length && compareEntries.length < 2)}
              onclick={compareCurrent}
            >
              Compare
            </button>
          </div>
          <div class="review-viewer">
            {#if viewerLoading}
              <div class="review-viewer-placeholder">Preparing preview…</div>
            {:else if viewerError}
              <p class="error small">{viewerError}</p>
            {:else if viewerProxyUrl}
              {#key viewerProxyUrl}
                <video
                  class="review-video"
                  src={viewerProxyUrl}
                  controls
                  playsinline
                  preload="metadata"
                  onerror={() => {
                    viewerProxyUrl = '';
                    viewerError = 'The browser could not load the preview video.';
                  }}
                ></video>
              {/key}
            {:else if viewerItem && viewerItem.status !== 'completed'}
              <div class="review-viewer-placeholder">
                Render is {statusLabel(viewerItem.status)}. The preview video is available once
                it completes.
              </div>
            {:else}
              <div class="review-viewer-placeholder">
                Select a completed render or the original source to preview.
              </div>
            {/if}
          </div>
        </div>
      </div>
    </section>
  {:else}
    <section class="panel">
      <div class="empty-state compact">
        <strong>No preview sessions yet</strong>
        <p>Create a preview session to render pipeline candidates and compare them here.</p>
        <button type="button" class="primary small" onclick={openComposer}>
          + New preview session
        </button>
      </div>
    </section>
  {/if}
</div>

<style>
  .media-view {
    display: flex;
    flex-direction: column;
    gap: 0.85rem;
    min-width: 0;
  }

  .review-toolbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.55rem 0.75rem;
  }

  .review-session-picker {
    min-width: 0;
    flex: 1 1 360px;
  }

  .review-session-picker select {
    min-width: 0;
    flex: 1 1 auto;
    max-width: 640px;
  }

  .session-head {
    align-items: center;
    flex-wrap: wrap;
  }

  .session-heading {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    min-width: 0;
  }

  .session-heading h3 {
    margin: 0;
    font-size: 1.05rem;
  }

  .session-meta {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.3rem 0.65rem;
    padding: 0.45rem 0.6rem;
    background: #11161d;
    border: 1px solid var(--border-soft);
    border-radius: var(--radius-sm);
    min-width: 0;
  }

  .session-meta code {
    flex: 1 1 220px;
    background: transparent;
    padding: 0;
    min-width: 0;
  }

  .clip-meta {
    white-space: nowrap;
  }

  .review-workspace {
    display: flex;
    flex-direction: column;
    gap: 0.75rem;
  }

  .review-body {
    display: grid;
    grid-template-columns: minmax(210px, 270px) minmax(0, 1fr);
    gap: 0.85rem;
    align-items: start;
  }

  @media (max-width: 900px) {
    .review-body {
      grid-template-columns: 1fr;
    }

    .review-stage {
      order: -1;
    }
  }

  .review-navigator {
    display: flex;
    flex-direction: column;
    gap: 0.45rem;
    min-width: 0;
  }

  .review-navigator .section-head {
    justify-content: flex-start;
    gap: 0.45rem;
  }

  .review-list {
    display: flex;
    flex-direction: column;
    gap: 0.4rem;
  }

  .review-original-row {
    display: flex;
    flex-direction: column;
    align-items: stretch;
    gap: 0.12rem;
    width: 100%;
    padding: 0.55rem;
    text-align: left;
    background: #11161d;
    border: 1px solid var(--border-soft);
    border-radius: var(--radius-sm);
  }

  .review-original-row:hover {
    background: var(--panel-2);
  }

  .review-original-row.active {
    border-color: rgba(105, 167, 255, 0.55);
    background: var(--accent-soft);
  }

  .add-candidate-row > summary {
    cursor: pointer;
    color: var(--accent);
    font-size: 0.86rem;
    font-weight: 600;
  }

  .add-candidate-row .details-body {
    display: flex;
    flex-direction: column;
    gap: 0.65rem;
    margin-top: 0.55rem;
  }

  .review-stage {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
    min-width: 0;
  }

  .review-stage-head {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 0.6rem;
    flex-wrap: wrap;
  }

  .review-stage-title {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 0.25rem 0.55rem;
    min-width: 0;
  }

  .review-viewer {
    display: flex;
    align-items: center;
    justify-content: center;
    min-height: 260px;
    background: #05070a;
    border: 1px solid var(--border-soft);
    border-radius: var(--radius-sm);
    overflow: hidden;
  }

  .review-video {
    display: block;
    width: 100%;
    max-height: 66vh;
    background: #000;
  }

  .review-viewer-placeholder {
    color: var(--text-muted);
    font-size: 0.86rem;
    padding: 2rem 1rem;
    text-align: center;
  }
</style>
