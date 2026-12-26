<script lang="ts">
  import { onDestroy } from 'svelte';
  import { api } from '../api';

  export let sourceRel = '';
  export let timestamp = 0;
  export let duration = 5;
  export let disabled = false;

  const MIN_DURATION = 0.1;
  const MAX_DURATION = 30;

  let loadedSource = '';
  let requestedKey = '';
  let loadSeq = 0;
  let sourceDuration = 0;
  let proxyUrl = '';
  let loading = false;
  let error = '';
  let debounceTimer: ReturnType<typeof setTimeout> | null = null;
  let videoEl: HTMLVideoElement;
  let timelineEl: HTMLDivElement;
  let dragMode: 'start' | 'end' | 'move' | null = null;
  let moveOffset = 0;

  $: rawStart = Math.max(0, finiteOr(Number(timestamp), 0));
  $: startValue = roundTenth(
    sourceDuration >= MIN_DURATION
      ? Math.min(rawStart, Math.max(0, sourceDuration - MIN_DURATION))
      : rawStart,
  );
  $: maxDuration =
    sourceDuration >= MIN_DURATION
      ? Math.min(MAX_DURATION, Math.max(MIN_DURATION, sourceDuration - startValue))
      : MAX_DURATION;
  $: durationValue = roundTenth(
    Math.max(MIN_DURATION, Math.min(maxDuration, finiteOr(Number(duration), 5))),
  );
  $: endValue =
    sourceDuration >= MIN_DURATION
      ? Math.min(sourceDuration, startValue + durationValue)
      : startValue + durationValue;
  $: startPct = sourceDuration >= MIN_DURATION ? (startValue / sourceDuration) * 100 : 0;
  $: endPct = sourceDuration >= MIN_DURATION ? (endValue / sourceDuration) * 100 : 0;
  $: widthPct = Math.max(0, endPct - startPct);

  $: if (sourceRel !== loadedSource) {
    loadedSource = sourceRel;
    sourceDuration = 0;
    proxyUrl = '';
    error = '';
    requestedKey = '';
    loadSeq += 1;
    loading = false;
    dragMode = null;
    if (debounceTimer) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
    if (sourceRel) timestamp = 0;
  }

  $: if (sourceRel && sourceRel === loadedSource) {
    const ts = finiteOr(Number(timestamp), 0);
    const dur = Math.min(MAX_DURATION, Math.max(MIN_DURATION, finiteOr(Number(duration), 5)));
    const key = keyFor(sourceRel, ts, dur);
    if (key !== requestedKey) schedulePreview(key, !proxyUrl);
  }

  function finiteOr(value: number, fallback: number): number {
    return Number.isFinite(value) ? value : fallback;
  }

  function roundTenth(value: number): number {
    return Math.round(value * 10) / 10;
  }

  function keyFor(source: string, ts: number, dur: number): string {
    return `${source}|${Math.max(0, ts).toFixed(3)}|${dur.toFixed(3)}`;
  }

  function formatTime(seconds: number): string {
    if (!Number.isFinite(seconds)) return '0:00.0';
    const safe = Math.max(0, seconds);
    const minutes = Math.floor(safe / 60);
    const secs = safe - minutes * 60;
    return `${minutes}:${secs.toFixed(1).padStart(4, '0')}`;
  }

  function schedulePreview(key: string, immediate: boolean) {
    requestedKey = key;
    if (debounceTimer) clearTimeout(debounceTimer);
    const run = () => {
      debounceTimer = null;
      void loadPreview();
    };
    if (immediate) {
      run();
    } else {
      debounceTimer = setTimeout(run, 250);
    }
  }

  async function loadPreview() {
    if (!sourceRel) return;
    const seq = ++loadSeq;
    const requestedSource = sourceRel;
    const ts = Math.max(0, finiteOr(Number(timestamp), 0));
    const dur = Math.min(MAX_DURATION, Math.max(MIN_DURATION, finiteOr(Number(duration), 5)));
    loading = true;
    error = '';
    try {
      const info = await api.createSourceProxy(requestedSource, ts, dur);
      if (seq !== loadSeq || requestedSource !== sourceRel) return;
      sourceDuration = info.source_duration || 0;
      proxyUrl = info.url;
      if (sourceDuration >= MIN_DURATION) {
        let newTs = ts;
        const maxStart = Math.max(0, sourceDuration - MIN_DURATION);
        if (newTs > maxStart + 0.0005) newTs = roundTenth(maxStart);
        let newDur = dur;
        const maxDur = Math.min(MAX_DURATION, Math.max(MIN_DURATION, sourceDuration - newTs));
        if (newDur > maxDur + 0.0005) newDur = roundTenth(maxDur);
        const tsChanged = Math.abs(newTs - ts) > 0.0005;
        const durChanged = Math.abs(newDur - dur) > 0.0005;
        if (tsChanged || durChanged) {
          timestamp = newTs;
          duration = newDur;
          if (!tsChanged) {
            const clampedKey = keyFor(requestedSource, newTs, newDur);
            if (Math.abs((info.window_duration || 0) - newDur) <= 0.06) {
              requestedKey = clampedKey;
            }
          }
        }
      }
      loading = false;
    } catch (exc) {
      if (seq !== loadSeq || requestedSource !== sourceRel) return;
      loading = false;
      error = exc instanceof Error ? exc.message : String(exc);
    }
  }

  function applyStart(value: number): number {
    let ts = roundTenth(Math.max(0, value));
    if (sourceDuration >= MIN_DURATION) {
      const maxStart = Math.max(0, sourceDuration - MIN_DURATION);
      ts = Math.min(ts, maxStart);
      const maxDur = Math.min(
        MAX_DURATION,
        Math.max(MIN_DURATION, sourceDuration - ts),
      );
      if (durationValue > maxDur) duration = roundTenth(maxDur);
    }
    timestamp = Math.max(0, ts);
    return timestamp;
  }

  function applyDuration(value: number): number {
    let dur = roundTenth(Math.max(MIN_DURATION, Math.min(MAX_DURATION, value)));
    if (sourceDuration >= MIN_DURATION) {
      const maxDur = Math.min(
        MAX_DURATION,
        Math.max(MIN_DURATION, sourceDuration - startValue),
      );
      dur = Math.min(dur, maxDur);
    }
    duration = dur;
    return duration;
  }

  function onStartNumber(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    const value = Number(input.value);
    if (!Number.isFinite(value)) {
      input.value = String(startValue);
      return;
    }
    input.value = String(applyStart(value));
  }

  function onDurationNumber(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    const value = Number(input.value);
    if (!Number.isFinite(value)) {
      input.value = String(durationValue);
      return;
    }
    input.value = String(applyDuration(value));
  }

  function pointerTime(event: PointerEvent): number {
    if (!timelineEl || sourceDuration <= 0) return 0;
    const rect = timelineEl.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
    return ratio * sourceDuration;
  }

  function beginDrag(event: PointerEvent, mode: 'start' | 'end' | 'move') {
    if (disabled || sourceDuration < MIN_DURATION || event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    dragMode = mode;
    if (mode === 'move') moveOffset = pointerTime(event) - startValue;
    timelineEl.setPointerCapture(event.pointerId);
  }

  function onTimelineDown(event: PointerEvent) {
    if (disabled || sourceDuration < MIN_DURATION || event.button !== 0) return;
    event.preventDefault();
    applyStart(pointerTime(event));
    dragMode = 'start';
    timelineEl.setPointerCapture(event.pointerId);
  }

  function onTimelineMove(event: PointerEvent) {
    if (!dragMode || sourceDuration < MIN_DURATION) return;
    const time = pointerTime(event);
    if (dragMode === 'start') {
      applyStart(time);
    } else if (dragMode === 'end') {
      const newEnd = Math.max(
        startValue + MIN_DURATION,
        Math.min(startValue + MAX_DURATION, Math.min(sourceDuration, time)),
      );
      applyDuration(newEnd - startValue);
    } else {
      const maxStart = Math.max(0, sourceDuration - durationValue);
      applyStart(Math.max(0, Math.min(maxStart, time - moveOffset)));
    }
  }

  function onTimelineUp(event: PointerEvent) {
    if (!dragMode) return;
    dragMode = null;
    try {
      timelineEl?.releasePointerCapture(event.pointerId);
    } catch {
      // ignore
    }
  }

  onDestroy(() => {
    loadSeq += 1;
    if (debounceTimer) clearTimeout(debounceTimer);
  });
</script>

<div class="source-range-picker">
  <div class="source-preview-frame">
    {#if proxyUrl}
      {#key proxyUrl}
        <video
          bind:this={videoEl}
          src={proxyUrl}
          controls
          playsinline
          preload="metadata"
          onerror={() => {
            loading = false;
            error = 'The browser could not load the source preview.';
          }}
        ></video>
      {/key}
    {:else}
      <div class="source-preview-placeholder">
        {loading ? 'Preparing source preview…' : error ? 'Preview unavailable.' : 'Select a source to preview.'}
      </div>
    {/if}
    {#if loading && proxyUrl}
      <span class="source-preview-badge">Updating preview…</span>
    {/if}
  </div>
  {#if error}
    <p class="error small">{error}</p>
  {/if}
  {#if sourceDuration >= MIN_DURATION}
    <div class="source-timeline-wrap">
      <div
        class="source-timeline"
        bind:this={timelineEl}
        onpointerdown={onTimelineDown}
        onpointermove={onTimelineMove}
        onpointerup={onTimelineUp}
        onpointercancel={onTimelineUp}
        role="presentation"
        aria-label="Source clip range timeline"
      >
        <div
          class="timeline-selection"
          style={`left: ${startPct}%; width: ${Math.max(widthPct, 0.5)}%`}
          onpointerdown={(event) => beginDrag(event, 'move')}
        ></div>
        <button
          type="button"
          class="timeline-handle start"
          style={`left: ${startPct}%`}
          aria-label="Drag clip start"
          disabled={disabled}
          onpointerdown={(event) => beginDrag(event, 'start')}
        ></button>
        <button
          type="button"
          class="timeline-handle end"
          style={`left: ${endPct}%`}
          aria-label="Drag clip end"
          disabled={disabled}
          onpointerdown={(event) => beginDrag(event, 'end')}
        ></button>
      </div>
      <div class="source-timeline-labels">
        <span>Selected {formatTime(startValue)} → {formatTime(endValue)} ({durationValue.toFixed(1)}s)</span>
        <span>Source duration {formatTime(sourceDuration)}</span>
      </div>
    </div>
  {/if}
  <div class="form-grid">
    <label class="field">
      <span class="option-label">Start timestamp (seconds)</span>
      <input
        type="number"
        min="0"
        max={sourceDuration >= MIN_DURATION ? Math.max(0, sourceDuration - durationValue) : undefined}
        step="0.1"
        value={startValue}
        onchange={onStartNumber}
        disabled={disabled}
      />
    </label>
    <label class="field">
      <span class="option-label">Clip duration (seconds, max 30)</span>
      <input
        type="number"
        min={MIN_DURATION}
        max={Math.max(
          MIN_DURATION,
          Math.min(MAX_DURATION, sourceDuration >= MIN_DURATION ? sourceDuration - startValue : MAX_DURATION),
        )}
        step="0.1"
        value={durationValue}
        onchange={onDurationNumber}
        disabled={disabled}
      />
    </label>
  </div>
</div>
