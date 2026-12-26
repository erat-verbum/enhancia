export type WorkerId = 'realviformer' | 'flashvsrplus' | 'subtitleconverter';

export interface OptionSpec {
  key: string;
  label: string;
  type: 'enum' | 'string' | 'integer' | 'boolean' | 'string_list' | 'integer_list';
  required: boolean;
  has_default: boolean;
  default?: unknown;
  choices?: string[];
  minimum?: number;
  description: string;
}

export interface WorkerSchema {
  id: WorkerId;
  label: string;
  default_url: string;
  options: OptionSpec[];
}

export interface WorkerStatus {
  id: WorkerId;
  label: string;
  url: string;
  schema: WorkerSchema;
}

export interface StageSpec {
  worker: WorkerId;
  options: Record<string, unknown>;
}

export interface Pipeline {
  id: string;
  slug: string;
  name: string;
  stages: StageSpec[];
  created_at: string;
  updated_at: string;
}

export interface PipelineSnapshot {
  pipeline_id: string | null;
  name: string;
  slug: string;
  stages: StageSpec[];
}

export interface StageState {
  index: number;
  worker: WorkerId;
  status: string;
  percent: number;
  eta_seconds: number | null;
  error: string | null;
  worker_job_id: string | null;
  worker_offline: boolean;
  started_at: string | null;
  finished_at: string | null;
}

export interface Item {
  id: string;
  kind: 'full' | 'preview';
  session_id: string | null;
  label: string;
  source_relpath: string;
  source_url: string | null;
  queue: 'normal' | 'priority' | null;
  position: number;
  pipeline_slug: string;
  pipeline_snapshot: PipelineSnapshot;
  output_relpath: string;
  status: string;
  stage_index: number;
  stages: StageState[];
  percent: number;
  eta_seconds: number | null;
  wait_reason: string | null;
  error: string | null;
  download_state: string;
  download_progress: number;
  download_error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
  can_edit: boolean;
  can_pause: boolean;
  can_resume: boolean;
  can_cancel: boolean;
  can_delete: boolean;
  can_rerun: boolean;
}

export interface PreviewCandidate {
  id: string;
  label: string;
  slug: string;
  item_id: string;
}

export interface PreviewSession {
  id: string;
  source_relpath: string;
  source_url: string | null;
  timestamp: number;
  duration: number;
  clip_relpath: string;
  clip_status:
    | 'download_pending'
    | 'downloading'
    | 'pending'
    | 'preparing'
    | 'ready'
    | 'failed';
  clip_error: string | null;
  download_progress: number;
  created_at: string;
  candidates: PreviewCandidate[];
}

export interface WeeklyWindow {
  days: number[];
  start: string;
  end: string;
}

export interface ExtraWindow {
  date: string;
  start: string;
  end: string;
}

export interface Settings {
  timezone: string;
  schedule_enabled: boolean;
  weekly_windows: WeeklyWindow[];
  skip_dates: string[];
  extra_windows: ExtraWindow[];
  inter_stage_delay_seconds: number;
  workers: Record<string, string>;
}

export interface AppState {
  settings: Settings;
  pipelines: Pipeline[];
  items: Item[];
  preview_sessions: PreviewSession[];
  workers: WorkerStatus[];
  worker_health: Record<string, boolean>;
}

export interface LibraryEntry {
  name: string;
  relpath: string;
  type: 'file' | 'directory';
  size?: number;
}

export interface LibraryListing {
  path: string;
  entries: LibraryEntry[];
}

export interface ProxyInfo {
  id: string;
  url: string;
  fps: number;
  fps_rational: string;
  source_duration: number;
  window_duration: number;
  width: number;
  height: number;
}

export interface CandidateInput {
  label: string;
  pipeline_id?: string;
  stages?: StageSpec[];
}

export interface CandidateDraft {
  key: number;
  label: string;
  mode: 'template' | 'custom';
  pipeline_id: string;
  stages: StageSpec[];
}

export interface CompareRequest {
  left: string;
  right: string;
  leftLabel: string;
  rightLabel: string;
  leftOffset?: number;
  rightOffset?: number;
}

export interface ActionMenuItem {
  label: string;
  onSelect: () => void;
  disabled?: boolean;
  danger?: boolean;
}
