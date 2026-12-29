import type {
  CandidateDraft,
  CandidateInput,
  JellyfinItem,
  JellyfinItemPage,
  JellyfinItemType,
  JellyfinLibrary,
  JellyfinSort,
  JellyfinTestResult,
  LibraryListing,
  Pipeline,
  ProxyInfo,
  Settings,
  StageSpec,
} from './types';

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { ...(init.headers as Record<string, string> | undefined) };
  if (typeof init.body === 'string') {
    headers['Content-Type'] = 'application/json';
  }
  const response = await fetch(path, { ...init, headers });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    const raw = await response.text().catch(() => '');
    try {
      const body = raw ? JSON.parse(raw) : null;
      if (body && typeof body.detail === 'string') detail = body.detail;
      else if (body && body.detail) detail = JSON.stringify(body.detail);
      else if (raw) detail = raw;
    } catch {
      if (raw) detail = raw;
    }
    throw new Error(detail);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

function json(method: string, body: unknown): RequestInit {
  return { method, body: JSON.stringify(body) };
}

export function cleanStages(stages: StageSpec[]): StageSpec[] {
  return stages.map((stage) => ({
    worker: stage.worker,
    options: Object.fromEntries(
      Object.entries(stage.options).filter(([, value]) => value !== undefined && value !== null),
    ),
  }));
}

export function candidatePayload(
  candidate: CandidateDraft,
  fallbackLabel: string,
): CandidateInput {
  const label = candidate.label.trim() || fallbackLabel;
  if (candidate.mode === 'template') return { label, pipeline_id: candidate.pipeline_id };
  return { label, stages: cleanStages(candidate.stages) };
}

export const api = {
  library: (path = '') =>
    request<LibraryListing>(`/api/library?path=${encodeURIComponent(path)}`),
  renameLibraryFile: (path: string, name: string) =>
    request<{ relpath: string }>('/api/library/file', json('PATCH', { path, name })),
  deleteLibraryFile: (path: string) =>
    request<void>(`/api/library/file?path=${encodeURIComponent(path)}`, { method: 'DELETE' }),

  createPipeline: (technicalName: string, displayName: string | null, stages: StageSpec[]) =>
    request<Pipeline>(
      '/api/pipelines',
      json('POST', {
        technical_name: technicalName,
        display_name: displayName || null,
        stages: cleanStages(stages),
      }),
    ),
  updatePipeline: (
    id: string,
    payload: { technical_name?: string; display_name?: string | null; stages?: StageSpec[] },
  ) => {
    const body: Record<string, unknown> = { ...payload };
    if (payload.stages) body.stages = cleanStages(payload.stages);
    return request<Pipeline>(`/api/pipelines/${id}`, json('PUT', body));
  },
  deletePipeline: (id: string) => request<void>(`/api/pipelines/${id}`, { method: 'DELETE' }),

  createItem: (
    source: Record<string, string>,
    pipeline_id: string,
    queue: string,
    output_name?: string,
    source_name?: string,
    jellyfin_rename_original = false,
  ) =>
    request(
      '/api/items',
      json('POST', {
        source,
        pipeline_id,
        queue,
        output_name: output_name || null,
        source_name: source_name || null,
        jellyfin_rename_original,
      }),
    ),
  uploadItem: (
    file: File,
    pipeline_id: string,
    queue: string,
    output_name?: string,
    source_name?: string,
  ) => {
    const params = new URLSearchParams({ filename: file.name, pipeline_id, queue });
    if (output_name) params.set('output_name', output_name);
    if (source_name) params.set('source_name', source_name);
    return request('/api/items/upload?' + params.toString(), {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: file,
    });
  },
  patchItem: (
    id: string,
    payload: {
      pipeline_id?: string | null;
      stages?: StageSpec[];
      output_name?: string;
      jellyfin_rename_original?: boolean;
    },
  ) => {
    const body: Record<string, unknown> = { ...payload };
    if (payload.stages) body.stages = cleanStages(payload.stages);
    return request(`/api/items/${id}`, json('PATCH', body));
  },
  deleteItem: (id: string) => request<void>(`/api/items/${id}`, { method: 'DELETE' }),
  itemAction: (id: string, action: 'pause' | 'resume' | 'cancel') =>
    request(`/api/items/${id}/${action}`, { method: 'POST' }),
  moveItem: (id: string, queue: 'normal' | 'priority') =>
    request(`/api/items/${id}/move`, json('POST', { queue })),
  rerunItem: (id: string, queue?: 'normal' | 'priority') =>
    request(`/api/items/${id}/rerun`, json('POST', { queue: queue ?? null })),
  reorderQueue: (queue: string, item_ids: string[]) =>
    request(`/api/queues/${queue}/reorder`, json('POST', { item_ids })),

  saveSettings: (settings: Settings) => request<Settings>('/api/settings', json('PUT', settings)),

  jellyfinLibraries: (options: { refresh?: boolean; signal?: AbortSignal } = {}) => {
    const params = new URLSearchParams();
    if (options.refresh) params.set('refresh', 'true');
    const query = params.toString();
    return request<JellyfinLibrary[]>(
      `/api/jellyfin/libraries${query ? `?${query}` : ''}`,
      { signal: options.signal },
    );
  },
  jellyfinItems: (
    libraryId: string,
    options: {
      search?: string;
      start?: number;
      limit?: number;
      itemType?: JellyfinItemType;
      sort?: JellyfinSort;
      withTotal?: boolean;
      signal?: AbortSignal;
    } = {},
  ) => {
    const params = new URLSearchParams({
      library_id: libraryId,
      search: options.search ?? '',
      start: String(options.start ?? 0),
      limit: String(options.limit ?? 50),
    });
    if (options.itemType && options.itemType !== 'all') {
      params.set('item_type', options.itemType);
    }
    if (options.sort && options.sort !== 'name') {
      params.set('sort', options.sort);
    }
    if (options.withTotal === false) params.set('with_total', 'false');
    return request<JellyfinItemPage>(`/api/jellyfin/items?${params.toString()}`, {
      signal: options.signal,
    });
  },
  jellyfinItem: (itemId: string) =>
    request<JellyfinItem>(`/api/jellyfin/items/${encodeURIComponent(itemId)}`),
  testJellyfin: (url?: string, apiKey?: string) =>
    request<JellyfinTestResult>(
      '/api/jellyfin/test',
      json('POST', { url: url || null, api_key: apiKey || null }),
    ),
  retryJellyfinDelivery: (itemId: string) =>
    request(`/api/items/${itemId}/jellyfin-retry`, { method: 'POST' }),

  uploadLibraryFile: (file: File, source_name?: string) => {
    const params = new URLSearchParams({ filename: file.name });
    if (source_name) params.set('source_name', source_name);
    return request<{ relpath: string }>('/api/library/uploads?' + params.toString(), {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: file,
    });
  },

  createPreviewSession: (payload: {
    source_relpath?: string;
    source_url?: string;
    source_jellyfin_id?: string;
    source_name?: string;
    timestamp: number;
    duration: number;
    candidates: CandidateInput[];
  }) => request('/api/previews/sessions', json('POST', payload)),
  addPreviewCandidate: (sessionId: string, candidate: CandidateInput) =>
    request(`/api/previews/sessions/${sessionId}/candidates`, json('POST', candidate)),
  deletePreviewSession: (sessionId: string) =>
    request<void>(`/api/previews/sessions/${sessionId}`, { method: 'DELETE' }),

  createSourceProxy: (path: string, timestamp: number, duration: number) =>
    request<ProxyInfo>('/api/source-proxy', json('POST', { path, timestamp, duration })),

  createProxy: (payload: {
    left: string;
    right: string;
    timestamp: number;
    duration?: number;
    audio?: 'left' | 'right' | 'none';
    left_offset?: number;
    right_offset?: number;
  }) => request<ProxyInfo>('/api/proxies', json('POST', payload)),
};
