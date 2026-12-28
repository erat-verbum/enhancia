import { describe, expect, it } from 'vitest';
import { buildCompareOptions } from './compare';
import type { AppState, Item, PreviewSession } from './types';

function makeItem(overrides: Partial<Item> = {}): Item {
  return {
    id: 'item_1',
    kind: 'full',
    session_id: null,
    label: 'Movie',
    source_relpath: 'jellyfin/Movie.mkv',
    source_url: null,
    queue: 'normal',
    position: 0,
    pipeline_slug: 'upscale',
    pipeline_snapshot: {
      pipeline_id: 'pipe_1',
      technical_name: 'Upscale 4x',
      display_name: 'Upscale',
      slug: 'upscale',
      stages: [],
    },
    output_relpath: 'upscale/outputs/Movie - Enhanced (Upscale 4x).mkv',
    status: 'completed',
    ...overrides,
  } as Item;
}

function makeSession(overrides: Partial<PreviewSession> = {}): PreviewSession {
  return {
    id: 'prev_1',
    source_relpath: 'jellyfin/Preview.mkv',
    source_url: null,
    source_jellyfin_id: null,
    timestamp: 0,
    duration: 5,
    clip_relpath: 'previews/prev_1/input.mkv',
    clip_status: 'ready',
    clip_error: null,
    download_progress: 100,
    created_at: '2026-01-01T00:00:00Z',
    candidates: [],
    ...overrides,
  } as PreviewSession;
}

function makeState(items: Item[], previewSessions: PreviewSession[]): AppState {
  return { items, preview_sessions: previewSessions } as unknown as AppState;
}

describe('buildCompareOptions', () => {
  it('hides download-backed preview sources until their clip is ready', () => {
    for (const field of ['source_url', 'source_jellyfin_id'] as const) {
      for (const status of ['download_pending', 'downloading', 'failed'] as const) {
        const state = makeState(
          [],
          [makeSession({ [field]: 'source-value', clip_status: status })],
        );
        expect(buildCompareOptions(state)).toEqual([]);
      }
    }

    const ready = makeState(
      [],
      [makeSession({ source_jellyfin_id: 'item_1', clip_status: 'ready' })],
    );
    expect(buildCompareOptions(ready).map((entry) => entry.relpath)).toEqual([
      'jellyfin/Preview.mkv',
    ]);
  });

  it('shows local preview sources before clip extraction finishes', () => {
    const pending = makeState(
      [],
      [makeSession({ source_relpath: 'uploads/local.mkv', clip_status: 'pending' })],
    );
    expect(buildCompareOptions(pending).map((entry) => entry.relpath)).toEqual([
      'uploads/local.mkv',
    ]);
  });

  it('hides a full-run source while it is still downloading and shows it afterwards', () => {
    const downloading = makeState(
      [makeItem({ status: 'downloading' })],
      [],
    );
    expect(buildCompareOptions(downloading)).toEqual([]);

    const completed = makeState([makeItem()], []);
    expect(buildCompareOptions(completed).map((entry) => entry.relpath)).toEqual([
      'jellyfin/Movie.mkv',
      'upscale/outputs/Movie - Enhanced (Upscale 4x).mkv',
    ]);
  });

  it('labels pipeline snapshots with display name fallback to technical name and custom stages', () => {
    const state = makeState(
      [
        makeItem(),
        makeItem({
          id: 'item_displayless',
          label: 'Second',
          source_relpath: 'jellyfin/Second.mkv',
          output_relpath: 'upscale/outputs/Second - Enhanced (Upscale 4x).mkv',
          pipeline_snapshot: {
            pipeline_id: 'pipe_1',
            technical_name: 'Upscale 4x',
            display_name: null,
            slug: 'upscale',
            stages: [],
          },
        }),
        makeItem({
          id: 'item_custom',
          kind: 'preview',
          session_id: 'prev_1',
          source_relpath: 'previews/prev_1/input.mkv',
          output_relpath: 'previews/prev_1/candidate/Custom.mkv',
          pipeline_snapshot: {
            pipeline_id: null,
            technical_name: 'custom',
            display_name: 'Custom stages',
            slug: 'custom',
            stages: [],
          },
        }),
      ],
      [
        makeSession({
          id: 'prev_custom',
          source_relpath: 'jellyfin/Preview.mkv',
          candidates: [
            {
              id: 'cand_custom',
              label: 'Custom candidate',
              slug: 'candidate',
              item_id: 'item_custom',
            },
          ],
        }),
      ],
    );
    const labels = buildCompareOptions(state).map((entry) => entry.label);
    expect(labels).toContain('Source — Movie');
    expect(labels).toContain('Output — Movie (Upscale)');
    expect(labels).toContain('Output — Second (Upscale 4x)');
    expect(labels).toContain('Preview render: Custom candidate — Custom stages');
  });

  it('adds completed preview candidate outputs', () => {
    const state = makeState(
      [
        makeItem({
          id: 'item_candidate',
          kind: 'preview',
          session_id: 'prev_1',
          label: 'Candidate config',
          source_relpath: 'previews/prev_1/candidate/input.mkv',
          output_relpath: 'previews/prev_1/candidate/Preview.mkv',
          pipeline_snapshot: {
            pipeline_id: null,
            technical_name: 'custom',
            display_name: 'Candidate config',
            slug: 'custom',
            stages: [],
          },
        }),
      ],
      [
        makeSession({
          source_jellyfin_id: 'jf_item',
          candidates: [
            { id: 'cand_1', label: 'Candidate config', slug: 'candidate', item_id: 'item_candidate' },
          ],
        }),
      ],
    );
    expect(buildCompareOptions(state).map((entry) => entry.relpath)).toEqual([
      'jellyfin/Preview.mkv',
      'previews/prev_1/candidate/Preview.mkv',
    ]);
    expect(buildCompareOptions(state).map((entry) => entry.label)).toContain(
      'Preview render: Candidate config — Custom stages',
    );
  });
});
