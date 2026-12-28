import { get, writable } from 'svelte/store';

export type View = 'work' | 'media' | 'setup';
export type MediaTab = 'library' | 'review';
export type SetupTab = 'pipelines' | 'settings';

export interface CompareRoute {
  left: string;
  right: string;
  leftLabel: string;
  rightLabel: string;
  leftOffset: number;
  rightOffset: number;
}

export interface AppRoute {
  view: View;
  mediaTab: MediaTab;
  setupTab: SetupTab;
  pipelineId: string | null;
  pipelineNew: boolean;
  previewSession: string | null;
  previewNew: boolean;
  previewSource: string | null;
  libraryPath: string;
  libraryFile: string | null;
  librarySource: 'local' | 'jellyfin';
  jellyfinLibrary: string;
  jellyfinItem: string | null;
  itemId: string | null;
  newJob: boolean;
  jobSource: string | null;
  compare: CompareRoute | null;
}

function defaultRoute(): AppRoute {
  return {
    view: 'work',
    mediaTab: 'library',
    setupTab: 'pipelines',
    pipelineId: null,
    pipelineNew: false,
    previewSession: null,
    previewNew: false,
    previewSource: null,
    libraryPath: '',
    libraryFile: null,
    librarySource: 'local',
    jellyfinLibrary: '',
    jellyfinItem: null,
    itemId: null,
    newJob: false,
    jobSource: null,
    compare: null,
  };
}

function parseOffset(value: string | null): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

const JELLYFIN_SOURCE_PREFIX = 'jellyfin:';
const JELLYFIN_SOURCE_ITEM_RE = /^[A-Za-z0-9-]{8,64}$/;

export function jellyfinSource(itemId: string): string {
  return `${JELLYFIN_SOURCE_PREFIX}${itemId}`;
}

export function jellyfinItemIdFromSource(source: string | null): string | null {
  if (!source || !source.startsWith(JELLYFIN_SOURCE_PREFIX)) return null;
  const itemId = source.slice(JELLYFIN_SOURCE_PREFIX.length);
  return JELLYFIN_SOURCE_ITEM_RE.test(itemId) ? itemId : null;
}

export function parseHash(raw: string): AppRoute {
  const route = defaultRoute();
  const hash = raw.startsWith('#') ? raw.slice(1) : raw;
  const [rawPath, rawQuery = ''] = hash.split('?');
  const segments = rawPath
    .split('/')
    .filter(Boolean)
    .map((segment) => {
      try {
        return decodeURIComponent(segment);
      } catch {
        return segment;
      }
    });
  const head = segments[0] ?? '';

  if (head === 'media') {
    route.view = 'media';
    if (segments[1] === 'review') {
      route.mediaTab = 'review';
      if (segments[2]) route.previewSession = segments[2];
    } else {
      route.mediaTab = 'library';
    }
  } else if (head === 'library' || head === 'add') {
    route.view = 'media';
    route.mediaTab = 'library';
  } else if (head === 'previews') {
    route.view = 'media';
    route.mediaTab = 'review';
    if (segments[1]) route.previewSession = segments[1];
  } else if (head === 'setup') {
    route.view = 'setup';
    route.setupTab = segments[1] === 'settings' ? 'settings' : 'pipelines';
    if (route.setupTab === 'pipelines') {
      if (segments[2] === 'new') route.pipelineNew = true;
      else if (segments[2]) route.pipelineId = segments[2];
    }
  } else if (head === 'pipelines') {
    route.view = 'setup';
    route.setupTab = 'pipelines';
    if (segments[1] === 'new') route.pipelineNew = true;
    else if (segments[1]) route.pipelineId = segments[1];
  } else if (head === 'settings') {
    route.view = 'setup';
    route.setupTab = 'settings';
  } else {
    // '', work, now, jobs, queue, history all land on the unified Work surface.
    route.view = 'work';
  }

  const query = new URLSearchParams(rawQuery);
  route.jellyfinLibrary = query.get('jfLib') ?? '';
  if (route.view === 'media' && route.mediaTab === 'library') {
    route.libraryPath = query.get('path') ?? '';
    route.libraryFile = query.get('file');
    route.librarySource = query.get('source') === 'jellyfin' ? 'jellyfin' : 'local';
    route.jellyfinItem = query.get('jfItem');
  }
  if (route.view === 'media' && route.mediaTab === 'review') {
    route.previewSession = query.get('session') ?? route.previewSession;
  }

  route.itemId = query.get('item');
  route.newJob = query.get('newJob') === '1';
  route.jobSource = query.get('jobSource');
  route.previewNew = query.get('newPreview') === '1';
  route.previewSource = query.get('previewSource');

  const left = query.get('cmp_l');
  const right = query.get('cmp_r');
  if (left && right) {
    route.compare = {
      left,
      right,
      leftLabel: query.get('cmp_ll') ?? left,
      rightLabel: query.get('cmp_rl') ?? right,
      leftOffset: parseOffset(query.get('cmp_lo')),
      rightOffset: parseOffset(query.get('cmp_ro')),
    };
  }
  return route;
}

export function serializeRoute(route: AppRoute): string {
  let path = '#/work';
  if (route.view === 'media') {
    path = route.mediaTab === 'review' ? '#/media/review' : '#/media/library';
  } else if (route.view === 'setup') {
    if (route.setupTab === 'settings') {
      path = '#/setup/settings';
    } else {
      path = '#/setup/pipelines';
      if (route.pipelineNew) path += '/new';
      else if (route.pipelineId) path += `/${encodeURIComponent(route.pipelineId)}`;
    }
  }
  const query = new URLSearchParams();
  if (route.view === 'media' && route.mediaTab === 'library') {
    if (route.libraryPath) query.set('path', route.libraryPath);
    if (route.libraryFile) query.set('file', route.libraryFile);
    if (route.librarySource === 'jellyfin') {
      query.set('source', 'jellyfin');
      if (route.jellyfinLibrary) query.set('jfLib', route.jellyfinLibrary);
      if (route.jellyfinItem) query.set('jfItem', route.jellyfinItem);
    } else if ((route.previewNew || route.newJob) && route.jellyfinLibrary) {
      query.set('jfLib', route.jellyfinLibrary);
    }
  } else if ((route.previewNew || route.newJob) && route.jellyfinLibrary) {
    query.set('jfLib', route.jellyfinLibrary);
  }
  if (route.view === 'media' && route.mediaTab === 'review' && route.previewSession) {
    query.set('session', route.previewSession);
  }
  if (route.itemId) query.set('item', route.itemId);
  if (route.newJob) query.set('newJob', '1');
  if (route.jobSource) query.set('jobSource', route.jobSource);
  if (route.previewNew) query.set('newPreview', '1');
  if (route.previewSource) query.set('previewSource', route.previewSource);
  if (route.compare) {
    query.set('cmp_l', route.compare.left);
    query.set('cmp_r', route.compare.right);
    query.set('cmp_ll', route.compare.leftLabel);
    query.set('cmp_rl', route.compare.rightLabel);
    query.set('cmp_lo', String(route.compare.leftOffset));
    query.set('cmp_ro', String(route.compare.rightOffset));
  }
  const qs = query.toString();
  return qs ? `${path}?${qs}` : path;
}

function initialRoute(): AppRoute {
  if (typeof window === 'undefined') return defaultRoute();
  return parseHash(window.location.hash);
}

export const route = writable<AppRoute>(initialRoute());

export function navigate(patch: Partial<AppRoute>, options: { replace?: boolean } = {}): void {
  const next: AppRoute = { ...get(route), ...patch };
  const hash = serializeRoute(next);
  if (typeof window !== 'undefined' && window.location.hash !== hash) {
    const url = `${window.location.pathname}${window.location.search}${hash}`;
    if (options.replace) history.replaceState(null, '', url);
    else history.pushState(null, '', url);
  }
  route.set(next);
}

export function navigateView(view: View): void {
  const current = get(route);
  const mediaTab: MediaTab =
    view === 'media' ? (current.view === 'media' ? current.mediaTab : 'library') : current.mediaTab;
  const setupTab: SetupTab =
    view === 'setup' ? (current.view === 'setup' ? current.setupTab : 'pipelines') : current.setupTab;
  navigate({
    view,
    mediaTab,
    setupTab,
    compare: null,
    itemId: null,
    pipelineNew: false,
    previewNew: false,
    previewSource: null,
    newJob: false,
    jobSource: null,
  });
}

export function navigateMediaTab(tab: MediaTab): void {
  navigate({
    view: 'media',
    mediaTab: tab,
    compare: null,
    itemId: null,
    previewNew: false,
    previewSource: null,
    newJob: false,
    jobSource: null,
  });
}

export function navigateSetupTab(tab: SetupTab): void {
  navigate({
    view: 'setup',
    setupTab: tab,
    pipelineNew: false,
    compare: null,
    itemId: null,
    previewNew: false,
    previewSource: null,
    newJob: false,
    jobSource: null,
  });
}

function syncFromLocation(): void {
  const parsed = parseHash(window.location.hash);
  const current = get(route);
  if (serializeRoute(parsed) !== serializeRoute(current)) {
    route.set(parsed);
  }
}

export function initRouter(): () => void {
  if (typeof window === 'undefined') return () => {};
  if (window.location.hash !== serializeRoute(get(route))) {
    history.replaceState(
      null,
      '',
      `${window.location.pathname}${window.location.search}${serializeRoute(get(route))}`,
    );
  }
  window.addEventListener('popstate', syncFromLocation);
  window.addEventListener('hashchange', syncFromLocation);
  return () => {
    window.removeEventListener('popstate', syncFromLocation);
    window.removeEventListener('hashchange', syncFromLocation);
  };
}
