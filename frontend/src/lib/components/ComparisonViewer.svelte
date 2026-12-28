<script lang="ts">
  import { onDestroy, onMount, tick } from 'svelte';
  import { api } from '../api';
  import type { CompareOption } from '../compare';
  import { formatClock } from '../format';
  import type { CompareRoute } from '../router';
  import Icon from './Icon.svelte';
  import type { ProxyInfo } from '../types';

  export let left: string;
  export let right: string;
  export let leftLabel: string;
  export let rightLabel: string;
  export let leftOffset = 0;
  export let rightOffset = 0;
  export let choices: CompareOption[] = [];
  export let onclose: () => void;
  export let onchange: (next: CompareRoute) => void = () => {};

  let videoEl: HTMLVideoElement;
  let canvasEl: HTMLCanvasElement;
  let containerEl: HTMLDivElement;

  let proxy: ProxyInfo | null = null;
  let proxyUrl = '';
  let loading = true;
  let error = '';
  let windowStart = 0;
  let sourceDuration = 0;
  let fps = 25;
  let audioMode: 'original' | 'output' | 'muted' = 'original';
  let playing = false;
  let videoSeeking = false;
  let hasDrawnFrame = false;
  let loopPlayback = false;
  let timelineValue = 0;
  let scrubbing = false;
  let divider = 0.5;
  let zoom = 1;
  let panX = 0;
  let panY = 0;
  let panMode = false;

  let loadToken = 0;
  let activeMediaToken = -1;
  let pendingAutoplay = false;
  let destroyed = false;
  let raf = 0;
  let dragMode: 'divider' | 'pan' | null = null;
  let lastPanX = 0;
  let lastPanY = 0;
  let selectedLeftKey = '';
  let selectedRightKey = '';
  let mounted = false;
  let previousSidesKey = '';

  const WINDOW_SECONDS = 30;
  const INTERACTIVE_SELECTOR = [
    'button',
    'a[href]',
    'summary',
    'input',
    'select',
    'textarea',
    '[contenteditable]',
    '[role="button"]',
    '[role="link"]',
    '[role="menuitem"]',
    '[role="option"]',
    '[role="checkbox"]',
    '[role="switch"]',
    '[role="tab"]',
    '[role="slider"]',
  ].join(', ');

  $: sidesKey = `${left}\n${right}\n${leftOffset}\n${rightOffset}`;
  $: if (mounted && sidesKey !== previousSidesKey) {
    previousSidesKey = sidesKey;
    syncChoiceKeys();
    reloadComparisonPreservingView();
  }
  $: if (choices.length > 0) syncChoiceKeys();

  function findChoiceKey(relpath: string, offset: number): string | null {
    const match = choices.find(
      (choice) => choice.relpath === relpath && Math.abs(choice.offset - offset) < 0.001,
    );
    return match?.key ?? null;
  }

  function syncChoiceKeys() {
    selectedLeftKey = findChoiceKey(left, leftOffset) ?? '';
    selectedRightKey = findChoiceKey(right, rightOffset) ?? '';
  }

  function currentChoice(
    key: string, relpath: string, label: string, offset: number,
  ): CompareOption {
    return choices.find((choice) => choice.key === key) ?? { key, relpath, label, offset };
  }

  function publishSides(nextLeft: CompareOption, nextRight: CompareOption) {
    const next: CompareRoute = {
      left: nextLeft.relpath,
      right: nextRight.relpath,
      leftLabel: nextLeft.label,
      rightLabel: nextRight.label,
      leftOffset: nextLeft.offset,
      rightOffset: nextRight.offset,
    };
    if (
      next.left === left &&
      next.right === right &&
      next.leftLabel === leftLabel &&
      next.rightLabel === rightLabel &&
      next.leftOffset === leftOffset &&
      next.rightOffset === rightOffset
    ) {
      return;
    }
    onchange(next);
  }

  function reloadComparisonPreservingView() {
    const wasPlaying = Boolean(videoEl && !videoEl.paused && !videoEl.ended);
    const keepTime = scrubbing ? timelineValue : currentAbsolute();
    scrubbing = false;
    void loadProxy(Math.max(0, keepTime), wasPlaying, true);
  }

  function chooseSide(side: 'left' | 'right', key: string) {
    const choice = choices.find((entry) => entry.key === key);
    if (!choice) return;
    const oldLeft = currentChoice(selectedLeftKey, left, leftLabel, leftOffset);
    const oldRight = currentChoice(selectedRightKey, right, rightLabel, rightOffset);
    if (side === 'left') {
      if (key === selectedLeftKey) return;
      if (key === selectedRightKey) {
        publishSides(choice, oldLeft);
      } else {
        publishSides(choice, oldRight);
      }
    } else {
      if (key === selectedRightKey) return;
      if (key === selectedLeftKey) {
        publishSides(oldRight, choice);
      } else {
        publishSides(oldLeft, choice);
      }
    }
  }

  function swapSides() {
    const oldLeft = currentChoice(selectedLeftKey, left, leftLabel, leftOffset);
    const oldRight = currentChoice(selectedRightKey, right, rightLabel, rightOffset);
    publishSides(oldRight, oldLeft);
  }

  function currentAbsolute(): number {
    if (!videoEl || !Number.isFinite(videoEl.currentTime)) return windowStart;
    return windowStart + videoEl.currentTime;
  }

  async function loadProxy(start: number, autoplay = false, allowFallback = false) {
    const token = ++loadToken;
    loading = true;
    error = '';
    pendingAutoplay = autoplay;
    timelineValue = Math.max(0, start);
    if (videoEl) videoEl.pause();
    try {
      const audio = audioMode === 'output' ? 'right' : 'left';
      const info = await api.createProxy({
        left,
        right,
        timestamp: Math.max(0, start),
        duration: WINDOW_SECONDS,
        audio,
        left_offset: leftOffset,
        right_offset: rightOffset,
      });
      if (destroyed || token !== loadToken) return;
      proxy = info;
      sourceDuration = info.source_duration || 0;
      fps = info.fps || 25;
      windowStart = Math.max(0, start);
      proxyUrl = info.url;
      await tick();
      if (destroyed || token !== loadToken || !videoEl) return;
      activeMediaToken = token;
      videoEl.src = proxyUrl;
      videoEl.load();
    } catch (exc) {
      if (destroyed || token !== loadToken) return;
      if (allowFallback && start > 0) {
        void loadProxy(0, autoplay, false);
        return;
      }
      loading = false;
      error = exc instanceof Error ? exc.message : String(exc);
    }
  }

  function onLoadedMetadata() {
    if (!videoEl || activeMediaToken !== loadToken) return;
    loading = false;
    error = '';
    videoEl.muted = audioMode === 'muted';
    try {
      videoEl.currentTime = 0;
    } catch {
      // ignore
    }
    if (pendingAutoplay) {
      pendingAutoplay = false;
      void resumePlayback();
    } else {
      playing = false;
    }
  }

  async function resumePlayback() {
    if (!videoEl) return;
    try {
      await videoEl.play();
    } catch {
      const wasMuted = videoEl.muted;
      try {
        videoEl.muted = true;
        await videoEl.play();
        videoEl.muted = wasMuted;
      } catch {
        videoEl.muted = wasMuted;
        playing = false;
      }
    }
  }

  async function playVideo() {
    if (!videoEl || loading) return;
    try {
      await videoEl.play();
    } catch {
      playing = false;
    }
  }

  function pauseVideo() {
    videoEl?.pause();
  }

  function togglePlay() {
    if (!videoEl || loading) return;
    if (videoEl.paused) {
      if (videoEl.ended) videoEl.currentTime = 0;
      void playVideo();
    } else {
      pauseVideo();
    }
  }

  function seekTo(target: number) {
    if (!videoEl || !proxy) return;
    const limit = Math.max(0, sourceDuration > 0 ? sourceDuration - 0.05 : target);
    const time = Math.max(0, Math.min(limit, target));
    const windowEnd = windowStart + (proxy.window_duration || 0);
    timelineValue = time;
    if (videoEl.readyState >= 1 && time >= windowStart && time < windowEnd - 0.01) {
      videoEl.currentTime = Math.max(0, time - windowStart);
    } else {
      const wasPlaying = playing && !(videoEl?.paused ?? true);
      void loadProxy(time, wasPlaying);
    }
  }

  function onSeekInput(event: Event) {
    scrubbing = true;
    timelineValue = Number((event.currentTarget as HTMLInputElement).value);
  }

  function onSeekChange(event: Event) {
    scrubbing = false;
    seekTo(Number((event.currentTarget as HTMLInputElement).value));
  }

  function stepFrame(delta: number) {
    if (!videoEl || loading) return;
    pauseVideo();
    const dt = 1 / (fps || 25);
    seekTo(currentAbsolute() + delta * dt);
  }

  function handleEnded() {
    playing = false;
    if (!proxy) return;
    const nextStart = windowStart + (proxy.window_duration || 0);
    if (sourceDuration > 0 && nextStart < sourceDuration - 0.05) {
      void loadProxy(nextStart, true);
      return;
    }
    if (loopPlayback) {
      if (windowStart > 0.001) {
        void loadProxy(0, true);
      } else {
        videoEl.currentTime = 0;
        void playVideo();
      }
    }
  }

  function changeAudio() {
    if (!videoEl) return;
    if (audioMode === 'muted') {
      videoEl.muted = true;
      return;
    }
    videoEl.muted = false;
    const wasPlaying = playing;
    const at = currentAbsolute();
    void loadProxy(at, wasPlaying);
  }

  function resetZoom() {
    zoom = 1;
    panX = 0;
    panY = 0;
  }

  async function toggleFullscreen() {
    if (!containerEl) return;
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await containerEl.requestFullscreen();
    } catch {
      // ignore unsupported fullscreen
    }
  }

  function drawRoundedRect(
    ctx: CanvasRenderingContext2D,
    x: number,
    y: number,
    w: number,
    h: number,
    r: number,
  ) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  function drawCanvas() {
    if (!canvasEl || !containerEl) return;
    const rect = containerEl.getBoundingClientRect();
    const cw = Math.max(1, Math.floor(rect.width));
    const ch = Math.max(1, Math.floor(rect.height));
    const dpr = window.devicePixelRatio || 1;
    const bw = Math.max(1, Math.floor(cw * dpr));
    const bh = Math.max(1, Math.floor(ch * dpr));
    if (canvasEl.width !== bw || canvasEl.height !== bh) {
      canvasEl.width = bw;
      canvasEl.height = bh;
    }
    const ctx = canvasEl.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const ready =
      videoEl &&
      videoEl.readyState >= 2 &&
      videoEl.videoWidth > 0 &&
      proxy &&
      !loading &&
      !videoSeeking;
    if (!ready) {
      if (!hasDrawnFrame) {
        ctx.fillStyle = '#0b0d10';
        ctx.fillRect(0, 0, cw, ch);
      }
      return;
    }
    ctx.fillStyle = '#0b0d10';
    ctx.fillRect(0, 0, cw, ch);
    if (ready) {
      const vw = videoEl.videoWidth;
      const vh = videoEl.videoHeight;
      const cellW = vw / 2;
      const baseScale = Math.min(cw / cellW, ch / vh);
      const scale = baseScale * zoom;
      const dw = cellW * scale;
      const dh = vh * scale;
      const dx = (cw - dw) / 2 + panX;
      const dy = (ch - dh) / 2 + panY;
      const divX = Math.max(0, Math.min(cw, divider * cw));

      ctx.save();
      ctx.beginPath();
      ctx.rect(0, 0, divX, ch);
      ctx.clip();
      ctx.drawImage(videoEl, 0, 0, cellW, vh, dx, dy, dw, dh);
      ctx.restore();

      ctx.save();
      ctx.beginPath();
      ctx.rect(divX, 0, cw - divX, ch);
      ctx.clip();
      ctx.drawImage(videoEl, cellW, 0, cellW, vh, dx, dy, dw, dh);
      ctx.restore();

      // Labels
      ctx.font = '600 12px system-ui, sans-serif';
      ctx.textBaseline = 'middle';
      ctx.textAlign = 'left';
      const leftText = leftLabel;
      const rightText = rightLabel;
      const lw = Math.ceil(ctx.measureText(leftText).width) + 16;
      const rw = Math.ceil(ctx.measureText(rightText).width) + 16;
      ctx.fillStyle = 'rgba(0,0,0,0.62)';
      drawRoundedRect(ctx, 10, 10, lw, 24, 6);
      ctx.fill();
      ctx.fillStyle = '#f4f5f7';
      ctx.fillText(leftText, 18, 22);
      drawRoundedRect(ctx, cw - rw - 10, 10, rw, 24, 6);
      ctx.fill();
      ctx.textAlign = 'right';
      ctx.fillText(rightText, cw - 18, 22);
      ctx.textAlign = 'left';

      // Draggable divider and handle.
      ctx.fillStyle = '#ffffff';
      ctx.fillRect(divX - 1, 0, 2, ch);
      const handleY = ch / 2;
      ctx.beginPath();
      ctx.arc(divX, handleY, 15, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = 'rgba(0,0,0,0.25)';
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.fillStyle = '#111827';
      ctx.font = '700 14px system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText('↔', divX, handleY + 1);
      hasDrawnFrame = true;
    }

    if (!scrubbing && videoEl && !loading) {
      const pos = currentAbsolute();
      if (Number.isFinite(pos)) timelineValue = Math.min(Math.max(pos, 0), Math.max(sourceDuration, 0.1));
    }
  }

  function loop() {
    drawCanvas();
    raf = requestAnimationFrame(loop);
  }

  function pointerDown(event: PointerEvent) {
    if (!canvasEl) return;
    canvasEl.setPointerCapture(event.pointerId);
    const rect = canvasEl.getBoundingClientRect();
    const x = event.clientX - rect.left;
    if (panMode || event.altKey || event.button === 1 || event.button === 2) {
      dragMode = 'pan';
      lastPanX = event.clientX;
      lastPanY = event.clientY;
      event.preventDefault();
    } else if (event.button === 0) {
      dragMode = 'divider';
      divider = Math.max(0, Math.min(1, x / rect.width));
    }
  }

  function pointerMove(event: PointerEvent) {
    if (!dragMode || !canvasEl) return;
    if (dragMode === 'divider') {
      const rect = canvasEl.getBoundingClientRect();
      divider = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
    } else {
      panX += event.clientX - lastPanX;
      panY += event.clientY - lastPanY;
      lastPanX = event.clientX;
      lastPanY = event.clientY;
    }
  }

  function pointerUp(event: PointerEvent) {
    dragMode = null;
    try {
      canvasEl?.releasePointerCapture(event.pointerId);
    } catch {
      // ignore
    }
  }

  function onWheel(event: WheelEvent) {
    if (!panMode && !event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    zoom = Math.max(1, Math.min(5, zoom - event.deltaY * 0.002));
  }

  function hasOpenSelect(target: HTMLElement | null): boolean {
    const select = target?.closest('select');
    if (!select) return false;
    try {
      return select.matches(':open');
    } catch {
      return false;
    }
  }

  function handleKeydown(event: KeyboardEvent) {
    if (event.defaultPrevented) return;
    const target = event.target instanceof HTMLElement ? event.target : null;
    if (event.key === 'Escape') {
      if (
        hasOpenSelect(target) ||
        (target &&
          (target.isContentEditable ||
            Boolean(target.closest('textarea, [contenteditable], input[type="text"], input[type="search"], input[type="url"], input[type="number"]'))))
      ) {
        return;
      }
      onclose();
      return;
    }
    if (target && (target.isContentEditable || target.closest(INTERACTIVE_SELECTOR))) return;
    if (event.key === ' ') {
      event.preventDefault();
      togglePlay();
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault();
      stepFrame(-1);
    } else if (event.key === 'ArrowRight') {
      event.preventDefault();
      stepFrame(1);
    } else if (event.key === 'l' || event.key === 'L') {
      event.preventDefault();
      loopPlayback = !loopPlayback;
    }
  }

  onMount(() => {
    previousSidesKey = `${left}\n${right}\n${leftOffset}\n${rightOffset}`;
    syncChoiceKeys();
    mounted = true;
    void loadProxy(0, false);
    raf = requestAnimationFrame(loop);
    window.addEventListener('keydown', handleKeydown);
    containerEl?.focus();
  });

  onDestroy(() => {
    destroyed = true;
    loadToken += 1;
    cancelAnimationFrame(raf);
    window.removeEventListener('keydown', handleKeydown);
    if (videoEl) {
      videoEl.pause();
      videoEl.removeAttribute('src');
      try {
        videoEl.load();
      } catch {
        // ignore
      }
    }
  });
</script>

<div class="modal-backdrop compare-backdrop" role="presentation">
  <div class="compare-modal" bind:this={containerEl} tabindex="-1">
    <header class="compare-head">
      <div class="compare-title">
        <h2>Compare</h2>
      </div>
      <div class="compare-choices">
        <label class="field compare-choice">
          <span class="option-label">Left</span>
          <select
            value={selectedLeftKey}
            onchange={(event) => chooseSide('left', event.currentTarget.value)}
            disabled={loading || choices.length === 0}
          >
            {#if !choices.some((choice) => choice.key === selectedLeftKey)}
              <option value={selectedLeftKey}>{leftLabel}</option>
            {/if}
            {#each choices as choice (choice.key)}
              <option value={choice.key}>{choice.label}</option>
            {/each}
          </select>
        </label>
        <button
          type="button"
          class="secondary small compare-swap"
          title="Swap left and right"
          onclick={swapSides}
          disabled={loading || choices.length < 2}
        >
          ⇄
        </button>
        <label class="field compare-choice">
          <span class="option-label">Right</span>
          <select
            value={selectedRightKey}
            onchange={(event) => chooseSide('right', event.currentTarget.value)}
            disabled={loading || choices.length === 0}
          >
            {#if !choices.some((choice) => choice.key === selectedRightKey)}
              <option value={selectedRightKey}>{rightLabel}</option>
            {/if}
            {#each choices as choice (choice.key)}
              <option value={choice.key}>{choice.label}</option>
            {/each}
          </select>
        </label>
      </div>
      <button
        type="button"
        class="icon-button"
        aria-label="Close compare viewer"
        title="Close compare viewer"
        onclick={onclose}
      >
        <Icon name="close" size={16} />
      </button>
    </header>

    <div class="compare-stage">
      <canvas
        class:pan-mode={panMode}
        bind:this={canvasEl}
        data-divider={divider.toFixed(3)}
        onpointerdown={pointerDown}
        onpointermove={pointerMove}
        onpointerup={pointerUp}
        onpointercancel={pointerUp}
        onwheel={onWheel}
        oncontextmenu={(event) => event.preventDefault()}
      ></canvas>
      <video
        class="compare-video"
        bind:this={videoEl}
        onloadedmetadata={onLoadedMetadata}
        onseeking={() => (videoSeeking = true)}
        onseeked={() => (videoSeeking = false)}
        onloadeddata={() => (videoSeeking = false)}
        onplay={() => (playing = true)}
        onpause={() => (playing = false)}
        onended={handleEnded}
        onerror={() => {
          if (activeMediaToken !== loadToken) return;
          loading = false;
          error = 'The browser could not load the compare video.';
        }}
        playsinline
        preload="auto"
      ></video>
      {#if loading}
        <div class="canvas-overlay">
          <div class="spinner"></div>
          <span>Preparing compare video…</span>
        </div>
      {/if}
      {#if error}
        <div class="canvas-overlay error-overlay">
          <span>{error}</span>
          <button type="button" class="secondary small" onclick={() => loadProxy(timelineValue)}>
            Retry
          </button>
        </div>
      {/if}
    </div>

    <div class="compare-controls">
      <div class="timeline-row">
        <span class="time-label">{formatClock(timelineValue)}</span>
        <input
          class="timeline"
          type="range"
          min="0"
          max={Math.max(sourceDuration, 0.1)}
          step="0.01"
          value={timelineValue}
          oninput={onSeekInput}
          onchange={onSeekChange}
          disabled={!proxy || loading}
          aria-label="Seek timeline"
        />
        <span class="time-label">{formatClock(sourceDuration)}</span>
      </div>
      <div class="controls-row">
        <div class="control-group">
          <button type="button" class="secondary" onclick={() => stepFrame(-1)} disabled={loading} title="Previous frame (←)">
            ⏴ Frame
          </button>
          <button type="button" class="primary" onclick={togglePlay} disabled={loading}>
            {playing ? '⏸ Pause' : '▶ Play'}
          </button>
          <button type="button" class="secondary" onclick={() => stepFrame(1)} disabled={loading} title="Next frame (→)">
            Frame ⏵
          </button>
          <button
            type="button"
            class="secondary small"
            class:active-tool={loopPlayback}
            aria-pressed={loopPlayback}
            disabled={loading}
            title="Loop the compare video (L)"
            onclick={() => (loopPlayback = !loopPlayback)}
          >
            🔁 Loop
          </button>
        </div>
        <div class="control-group">
          <label class="inline-field small">
            Zoom
            <input type="range" min="1" max="5" step="0.1" bind:value={zoom} />
            <span>{zoom.toFixed(1)}×</span>
          </label>
          <button
            type="button"
            class="secondary small"
            class:active-tool={panMode}
            title="Drag on the image to pan instead of moving the divider"
            onclick={() => (panMode = !panMode)}
          >
            ✋ Pan
          </button>
          <button type="button" class="secondary small" onclick={resetZoom} disabled={zoom === 1 && panX === 0 && panY === 0}>
            Reset view
          </button>
          <button type="button" class="secondary small" onclick={() => (divider = 0.5)}>
            Center divider
          </button>
        </div>
        <div class="control-group">
          <label class="inline-field small">
            Audio
            <select bind:value={audioMode} onchange={changeAudio} disabled={loading}>
              <option value="original">Left ({leftLabel})</option>
              <option value="output">Right ({rightLabel})</option>
              <option value="muted">Muted</option>
            </select>
          </label>
          <button type="button" class="secondary small" onclick={toggleFullscreen}>⛶ Fullscreen</button>
        </div>
      </div>
      <details class="compare-help">
        <summary>Controls &amp; shortcuts</summary>
        <p class="compare-hint">
          Drag on the image to move the divider, or toggle Pan to drag/pan (works on touch).
          Alt-drag (or right-drag) also pans when zoomed. Ctrl+wheel zooms, or plain wheel zooms
          while Pan mode is enabled. Space plays/pauses, ←/→ steps frames, and L toggles looping.
          Seeking outside the current 30-second window prepares a new compare video.
        </p>
      </details>
    </div>
  </div>
</div>
