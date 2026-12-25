<script lang="ts">
  import { onDestroy, onMount, tick } from 'svelte';
  import { api } from '../api';
  import { formatClock } from '../format';
  import type { ProxyInfo } from '../types';

  export let left: string;
  export let right: string;
  export let leftLabel: string;
  export let rightLabel: string;
  export let leftOffset = 0;
  export let rightOffset = 0;
  export let onclose: () => void;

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

  const WINDOW_SECONDS = 30;

  function currentAbsolute(): number {
    if (!videoEl || !Number.isFinite(videoEl.currentTime)) return windowStart;
    return windowStart + videoEl.currentTime;
  }

  async function loadProxy(start: number, autoplay = false) {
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
      void videoEl.play().catch(() => {
        playing = false;
      });
    } else {
      playing = false;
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
    if (videoEl.paused) void playVideo();
    else pauseVideo();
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
    ctx.fillStyle = '#0b0d10';
    ctx.fillRect(0, 0, cw, ch);

    const ready = videoEl && videoEl.readyState >= 2 && videoEl.videoWidth > 0 && proxy;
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
    if (!event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    zoom = Math.max(1, Math.min(5, zoom - event.deltaY * 0.002));
  }

  function handleKeydown(event: KeyboardEvent) {
    if (event.key === 'Escape') {
      onclose();
      return;
    }
    const target = event.target as HTMLElement | null;
    if (
      target &&
      (['INPUT', 'SELECT', 'TEXTAREA'].includes(target.tagName) || target.isContentEditable)
    ) {
      return;
    }
    if (event.key === ' ') {
      event.preventDefault();
      togglePlay();
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault();
      stepFrame(-1);
    } else if (event.key === 'ArrowRight') {
      event.preventDefault();
      stepFrame(1);
    }
  }

  onMount(() => {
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
      <div>
        <h2>Compare</h2>
        <p class="muted small">{leftLabel} ↔ {rightLabel}</p>
      </div>
      <button type="button" class="icon-button" title="Close compare viewer" onclick={onclose}>✕</button>
    </header>

    <div class="compare-stage">
      <canvas
        class:pan-mode={panMode}
        bind:this={canvasEl}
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
        onplay={() => (playing = true)}
        onpause={() => (playing = false)}
        onended={handleEnded}
        onerror={() => {
          if (activeMediaToken !== loadToken) return;
          loading = false;
          error = 'The browser could not load the comparison clip.';
        }}
        playsinline
        preload="auto"
      ></video>
      {#if loading}
        <div class="canvas-overlay">
          <div class="spinner"></div>
          <span>Preparing clip…</span>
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
              <option value="original">Original ({leftLabel})</option>
              <option value="output">Output ({rightLabel})</option>
              <option value="muted">Muted</option>
            </select>
          </label>
          <button type="button" class="secondary small" onclick={toggleFullscreen}>⛶ Fullscreen</button>
        </div>
      </div>
      <p class="muted small compare-hint">
        Drag on the image to move the divider, or toggle Pan to drag/pan (works on touch). Alt-drag
        (or right-drag) also pans when zoomed. Ctrl+wheel zooms. Space plays/pauses and ←/→ steps
        frames. Seeking outside the current 30-second window prepares a new clip.
      </p>
    </div>
  </div>
</div>
