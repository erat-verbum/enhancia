import { beforeEach, describe, expect, it } from 'vitest';
import { get } from 'svelte/store';
import {
  jellyfinItemIdFromSource,
  jellyfinSource,
  navigateMediaTab,
  navigateSetupTab,
  navigateView,
  parseHash,
  route,
  serializeRoute,
} from './router';

describe('hash router', () => {
  beforeEach(() => {
    route.set(parseHash(''));
  });

  it('defaults to the unified Work view', () => {
    const route = parseHash('');
    expect(route.view).toBe('work');
    expect(route.mediaTab).toBe('library');
    expect(route.setupTab).toBe('pipelines');
  });

  it('maps legacy top-level routes onto the three surfaces', () => {
    expect(parseHash('#/now').view).toBe('work');
    expect(parseHash('#/jobs/active').view).toBe('work');
    expect(parseHash('#/jobs/finished').view).toBe('work');
    expect(parseHash('#/queue').view).toBe('work');
    expect(parseHash('#/history').view).toBe('work');
    expect(parseHash('#/library?path=uploads')).toMatchObject({
      view: 'media',
      mediaTab: 'library',
      libraryPath: 'uploads',
    });
    expect(parseHash('#/previews/session-1')).toMatchObject({
      view: 'media',
      mediaTab: 'review',
      previewSession: 'session-1',
    });
    expect(parseHash('#/pipelines/pipe-123')).toMatchObject({
      view: 'setup',
      setupTab: 'pipelines',
      pipelineId: 'pipe-123',
    });
    expect(parseHash('#/settings')).toMatchObject({ view: 'setup', setupTab: 'settings' });
  });

  it('round-trips setup pipelines and new-pipeline state', () => {
    const selected = parseHash('#/setup/pipelines/pipe-123');
    expect(selected.view).toBe('setup');
    expect(selected.setupTab).toBe('pipelines');
    expect(selected.pipelineId).toBe('pipe-123');
    expect(serializeRoute(selected)).toBe('#/setup/pipelines/pipe-123');

    const creating = parseHash('#/setup/pipelines/new');
    expect(creating.pipelineNew).toBe(true);
    expect(serializeRoute(creating)).toBe('#/setup/pipelines/new');

    expect(serializeRoute(parseHash('#/setup/settings'))).toBe('#/setup/settings');
  });

  it('round-trips media library path and selected file', () => {
    const route = parseHash(
      '#/media/library?path=uploads&file=uploads%2Fnamed%20clip.mkv',
    );
    expect(route.view).toBe('media');
    expect(route.mediaTab).toBe('library');
    expect(route.libraryPath).toBe('uploads');
    expect(route.libraryFile).toBe('uploads/named clip.mkv');
    expect(serializeRoute(route)).toBe(
      '#/media/library?path=uploads&file=uploads%2Fnamed+clip.mkv',
    );
  });

  it('round-trips review session and composer state', () => {
    const route = parseHash(
      '#/media/review?session=session-9&newPreview=1&previewSource=uploads%2Fsource.mkv',
    );
    expect(route.view).toBe('media');
    expect(route.mediaTab).toBe('review');
    expect(route.previewSession).toBe('session-9');
    expect(route.previewNew).toBe(true);
    expect(route.previewSource).toBe('uploads/source.mkv');
    expect(serializeRoute(route)).toBe(
      '#/media/review?session=session-9&newPreview=1&previewSource=uploads%2Fsource.mkv',
    );
  });

  it('round-trips compare pair, offsets, labels, and inspector item', () => {
    const route = parseHash(
      '#/work?item=item-4&cmp_l=uploads%2Fa.mkv&cmp_r=uploads%2Fb.mkv&cmp_ll=Original&cmp_rl=Output&cmp_lo=1.5&cmp_ro=0',
    );
    expect(route.view).toBe('work');
    expect(route.itemId).toBe('item-4');
    expect(route.compare).toEqual({
      left: 'uploads/a.mkv',
      right: 'uploads/b.mkv',
      leftLabel: 'Original',
      rightLabel: 'Output',
      leftOffset: 1.5,
      rightOffset: 0,
    });
    const serialized = serializeRoute(route);
    expect(parseHash(serialized).compare).toEqual(route.compare);
    expect(parseHash(serialized).itemId).toBe('item-4');
  });

  it('round-trips composer state and source preset', () => {
    const route = parseHash(
      '#/media/library?newJob=1&jobSource=uploads%2Fpreset.mkv&path=uploads',
    );
    expect(route.newJob).toBe(true);
    expect(route.jobSource).toBe('uploads/preset.mkv');
    const serialized = serializeRoute(route);
    const reparsed = parseHash(serialized);
    expect(reparsed.newJob).toBe(true);
    expect(reparsed.jobSource).toBe('uploads/preset.mkv');
    expect(reparsed.libraryPath).toBe('uploads');
  });

  it('defaults bare media and setup paths to their first tabs', () => {
    expect(parseHash('#/media')).toMatchObject({ view: 'media', mediaTab: 'library' });
    expect(parseHash('#/setup')).toMatchObject({ view: 'setup', setupTab: 'pipelines' });
    expect(parseHash('#/media/review?session=prev_1')).toMatchObject({
      view: 'media',
      mediaTab: 'review',
      previewSession: 'prev_1',
    });
  });

  it('navigates surfaces and tabs while clearing overlays', () => {
    route.set(
      parseHash(
        '#/media/library?path=uploads&file=sample.mkv&item=item-1&newJob=1&jobSource=sample.mkv&cmp_l=a.mkv&cmp_r=b.mkv',
      ),
    );
    navigateMediaTab('review');
    let current = get(route);
    expect(current).toMatchObject({
      view: 'media',
      mediaTab: 'review',
      itemId: null,
      newJob: false,
      jobSource: null,
      compare: null,
    });
    expect(serializeRoute(current)).toBe('#/media/review');

    navigateSetupTab('settings');
    current = get(route);
    expect(current).toMatchObject({
      view: 'setup',
      setupTab: 'settings',
      pipelineNew: false,
      previewNew: false,
    });
    expect(serializeRoute(current)).toBe('#/setup/settings');

    navigateView('work');
    current = get(route);
    expect(current.view).toBe('work');
    expect(serializeRoute(current)).toBe('#/work');

    navigateView('media');
    current = get(route);
    expect(current).toMatchObject({ view: 'media', mediaTab: 'library' });
    expect(serializeRoute(current)).toBe('#/media/library?path=uploads&file=sample.mkv');
  });

  it('preserves Jellyfin library browser state in media library routes', () => {
    const parsed = parseHash(
      '#/media/library?source=jellyfin&jfLib=lib-1&jfItem=item-9&path=uploads&file=local.mkv',
    );
    expect(parsed).toMatchObject({
      view: 'media',
      mediaTab: 'library',
      librarySource: 'jellyfin',
      jellyfinLibrary: 'lib-1',
      jellyfinItem: 'item-9',
      libraryPath: 'uploads',
      libraryFile: 'local.mkv',
    });
    expect(serializeRoute(parsed)).toBe(
      '#/media/library?path=uploads&file=local.mkv&source=jellyfin&jfLib=lib-1&jfItem=item-9',
    );

    const local = parseHash('#/media/library?path=uploads');
    expect(local.librarySource).toBe('local');
    expect(local.jellyfinItem).toBeNull();
    expect(serializeRoute(local)).toBe('#/media/library?path=uploads');
  });

  it('round-trips Jellyfin composer source prefills and rejects lookalike local paths', () => {
    const itemId = 'abcdef0123456789abcdef0123456789';
    const source = jellyfinSource(itemId);
    expect(source).toBe(`jellyfin:${itemId}`);
    expect(jellyfinItemIdFromSource(source)).toBe(itemId);
    expect(jellyfinItemIdFromSource('uploads/source.mkv')).toBeNull();
    expect(jellyfinItemIdFromSource('jellyfin:local-name.mkv')).toBeNull();
    expect(jellyfinItemIdFromSource(null)).toBeNull();

    const parsed = parseHash(
      `#/media/review?newPreview=1&previewSource=${encodeURIComponent(source)}&jfLib=lib-1`,
    );
    expect(parsed.previewNew).toBe(true);
    expect(parsed.previewSource).toBe(source);
    expect(jellyfinItemIdFromSource(parsed.previewSource)).toBe(itemId);
    expect(parsed.jellyfinLibrary).toBe('lib-1');
    expect(serializeRoute(parsed)).toContain('jfLib=lib-1');
    expect(parseHash(serializeRoute(parsed))).toMatchObject({
      previewNew: true,
      previewSource: source,
      jellyfinLibrary: 'lib-1',
    });

    const full = parseHash(
      `#/work?newJob=1&jobSource=${encodeURIComponent(source)}&jfLib=lib-1`,
    );
    expect(full.newJob).toBe(true);
    expect(full.jellyfinLibrary).toBe('lib-1');
    expect(parseHash(serializeRoute(full))).toMatchObject({
      newJob: true,
      jobSource: source,
      jellyfinLibrary: 'lib-1',
    });

    const overLibrary = parseHash(
      `#/media/library?path=uploads&newJob=1&jobSource=${encodeURIComponent(source)}&jfLib=lib-1`,
    );
    expect(parseHash(serializeRoute(overLibrary))).toMatchObject({
      view: 'media',
      mediaTab: 'library',
      librarySource: 'local',
      newJob: true,
      jobSource: source,
      jellyfinLibrary: 'lib-1',
    });
  });

  it('clears a new pipeline draft when switching setup tabs', () => {
    route.set(parseHash('#/setup/pipelines/new?item=item-2'));
    navigateSetupTab('settings');
    const current = get(route);
    expect(current).toMatchObject({
      view: 'setup',
      setupTab: 'settings',
      pipelineNew: false,
      itemId: null,
    });
    expect(serializeRoute(current)).toBe('#/setup/settings');
  });
});
