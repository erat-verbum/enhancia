export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return '—';
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total}s`;
  const minutes = Math.floor(total / 60);
  const secs = total % 60;
  if (minutes < 60) return `${minutes}m ${secs}s`;
  const hours = Math.floor(minutes / 60);
  return `${hours}h ${minutes % 60}m`;
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString();
}

export function formatClock(seconds: number): string {
  if (!Number.isFinite(seconds)) return '0:00';
  const safe = Math.max(0, seconds);
  const minutes = Math.floor(safe / 60);
  const secs = Math.floor(safe % 60);
  return `${minutes}:${secs.toString().padStart(2, '0')}`;
}

export function formatBytes(bytes: number | undefined): string {
  if (bytes === undefined) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

export function basename(path: string): string {
  const parts = path.split('/');
  return parts[parts.length - 1] || path;
}

const STATUS_LABELS: Record<string, string> = {
  queued: 'Queued',
  downloading: 'Downloading',
  waiting_schedule: 'Waiting schedule',
  running: 'Running',
  submitting: 'Submitting',
  preempted: 'Preempted',
  paused: 'Paused',
  suspending: 'Suspending',
  suspended: 'Suspended',
  resuming: 'Resuming',
  reconciling: 'Reconciling',
  cancelling: 'Cancelling',
  pending: 'Pending',
  preparing: 'Preparing',
  completed: 'Completed',
  failed: 'Failed',
  cancelled: 'Cancelled',
  ready: 'Ready',
};

export function statusLabel(status: string): string {
  if (Object.prototype.hasOwnProperty.call(STATUS_LABELS, status)) {
    return STATUS_LABELS[status];
  }
  const spaced = status.replace(/_/g, ' ');
  return spaced ? spaced.charAt(0).toUpperCase() + spaced.slice(1) : '';
}

const WAIT_REASON_LABELS: Record<string, string> = {
  queued: '',
  downloading: '',
  'download paused': 'Download paused',
  'pausing for time window': 'Pausing for time window',
  'outside time window': 'Outside time window',
  paused: '',
  preempting: 'Pausing for higher-priority job',
  'waiting for higher-priority jobs': 'Waiting for higher-priority jobs',
  'worker offline, retrying': 'Worker offline — retrying',
  'reconciling worker job': 'Checking worker status',
  resuming: 'Resuming',
  'inter-stage delay': 'Waiting between stages',
};

export function waitReasonLabel(reason: string | null | undefined): string {
  const trimmed = reason?.trim() ?? '';
  if (!trimmed) return '';
  const key = trimmed.toLowerCase();
  if (Object.prototype.hasOwnProperty.call(WAIT_REASON_LABELS, key)) {
    return WAIT_REASON_LABELS[key];
  }
  return key.charAt(0).toUpperCase() + key.slice(1);
}

export function clipBadgeClass(status: string): string {
  if (status === 'ready') return 'status-completed';
  if (status === 'failed') return 'status-failed';
  if (status === 'downloading' || status === 'preparing') return 'status-running';
  return 'status-queued';
}

export function clipStatusText(session: {
  clip_status: string;
  download_progress: number;
}): string {
  if (session.clip_status === 'downloading') {
    return `Downloading ${Math.round(session.download_progress)}%`;
  }
  if (session.clip_status === 'download_pending') return 'Download queued';
  if (session.clip_status === 'ready') return 'Ready';
  if (session.clip_status === 'failed') return 'Failed';
  return `${statusLabel(session.clip_status)}…`;
}

export function isTerminal(status: string): boolean {
  return status === 'completed' || status === 'failed' || status === 'cancelled';
}

export function deliveryStatusLabel(state: string): string {
  switch (state) {
    case 'scheduled':
      return 'Jellyfin on completion';
    case 'pending':
      return 'Jellyfin retrying';
    case 'uploading':
      return 'Delivering to Jellyfin';
    case 'delivered':
      return 'Jellyfin delivered';
    case 'failed':
      return 'Jellyfin delivery failed';
    default:
      return 'Jellyfin delivery';
  }
}

export function pipelineLabel(pipeline: {
  display_name?: string | null;
  technical_name?: string;
  name?: string;
}): string {
  return pipeline.display_name?.trim() || pipeline.technical_name || pipeline.name || 'Pipeline';
}

export function pipelineTechnicalName(snapshot: {
  technical_name?: string;
  slug?: string;
  name?: string;
}): string {
  return snapshot.technical_name || snapshot.slug || snapshot.name || 'pipeline';
}

export const DAY_LABELS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
