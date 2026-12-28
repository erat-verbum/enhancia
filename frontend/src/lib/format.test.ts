import { describe, expect, it } from 'vitest';
import {
  basename,
  clipBadgeClass,
  clipStatusText,
  deliveryStatusLabel,
  formatBytes,
  formatClock,
  formatDuration,
  isTerminal,
  statusLabel,
  waitReasonLabel,
} from './format';
import { candidatePayload, cleanStages } from './api';

describe('format helpers', () => {
  it('formats durations', () => {
    expect(formatDuration(null)).toBe('—');
    expect(formatDuration(0)).toBe('0s');
    expect(formatDuration(65)).toBe('1m 5s');
    expect(formatDuration(3660)).toBe('1h 1m');
  });

  it('formats clocks', () => {
    expect(formatClock(0)).toBe('0:00');
    expect(formatClock(65.9)).toBe('1:05');
    expect(formatClock(Number.NaN)).toBe('0:00');
  });

  it('formats bytes and paths', () => {
    expect(formatBytes(512)).toBe('512 B');
    expect(formatBytes(2048)).toBe('2.0 KB');
    expect(basename('pipeline/outputs/film.mkv')).toBe('film.mkv');
    expect(basename('film.mkv')).toBe('film.mkv');
  });

  it('labels statuses in sentence case', () => {
    expect(statusLabel('waiting_schedule')).toBe('Waiting schedule');
    expect(statusLabel('downloading')).toBe('Downloading');
    expect(statusLabel('preempted')).toBe('Preempted');
    expect(statusLabel('submitting')).toBe('Submitting');
    expect(statusLabel('resuming')).toBe('Resuming');
    expect(statusLabel('reconciling')).toBe('Reconciling');
    expect(statusLabel('cancelling')).toBe('Cancelling');
    expect(statusLabel('completed')).toBe('Completed');
    expect(statusLabel('custom_stage_state')).toBe('Custom stage state');
    expect(isTerminal('completed')).toBe(true);
    expect(isTerminal('running')).toBe(false);
  });

  it('humanizes wait reasons consistently', () => {
    expect(waitReasonLabel('queued')).toBe('');
    expect(waitReasonLabel('outside time window')).toBe('Outside time window');
    expect(waitReasonLabel('pausing for time window')).toBe('Pausing for time window');
    expect(waitReasonLabel('preempting')).toBe('Pausing for higher-priority job');
    expect(waitReasonLabel('waiting for higher-priority jobs')).toBe(
      'Waiting for higher-priority jobs',
    );
    expect(waitReasonLabel('worker offline, retrying')).toBe('Worker offline — retrying');
    expect(waitReasonLabel('reconciling worker job')).toBe('Checking worker status');
    expect(waitReasonLabel('inter-stage delay')).toBe('Waiting between stages');
    expect(waitReasonLabel('something else')).toBe('Something else');
    expect(waitReasonLabel(null)).toBe('');
  });

  it('labels preview clip states', () => {
    expect(clipBadgeClass('ready')).toBe('status-completed');
    expect(clipBadgeClass('failed')).toBe('status-failed');
    expect(clipBadgeClass('downloading')).toBe('status-running');
    expect(clipBadgeClass('preparing')).toBe('status-running');
    expect(clipBadgeClass('pending')).toBe('status-queued');
    expect(clipStatusText({ clip_status: 'downloading', download_progress: 42.4 })).toBe(
      'Downloading 42%',
    );
    expect(clipStatusText({ clip_status: 'download_pending', download_progress: 0 })).toBe(
      'Download queued',
    );
    expect(clipStatusText({ clip_status: 'ready', download_progress: 100 })).toBe('Ready');
    expect(clipStatusText({ clip_status: 'failed', download_progress: 0 })).toBe('Failed');
    expect(clipStatusText({ clip_status: 'preparing', download_progress: 100 })).toBe(
      'Preparing…',
    );
  });

  it('labels Jellyfin delivery states', () => {
    expect(deliveryStatusLabel('scheduled')).toBe('Jellyfin on completion');
    expect(deliveryStatusLabel('pending')).toBe('Jellyfin retrying');
    expect(deliveryStatusLabel('uploading')).toBe('Delivering to Jellyfin');
    expect(deliveryStatusLabel('delivered')).toBe('Jellyfin delivered');
    expect(deliveryStatusLabel('failed')).toBe('Jellyfin delivery failed');
    expect(deliveryStatusLabel('none')).toBe('Jellyfin delivery');
  });

  it('cleans undefined optional options from stages before sending to the API', () => {
    const stages = cleanStages([
      { worker: 'subtitleconverter', options: { langs: undefined, workers: 8 } },
    ]);
    expect(stages).toEqual([
      { worker: 'subtitleconverter', options: { workers: 8 } },
    ]);
  });

  it('builds candidate payloads for pipeline and custom candidates', () => {
    expect(
      candidatePayload(
        {
          key: 1,
          label: '  ',
          mode: 'template',
          pipeline_id: 'pipe-1',
          stages: [],
        },
        'Candidate 1',
      ),
    ).toEqual({ label: 'Candidate 1', pipeline_id: 'pipe-1' });
    expect(
      candidatePayload(
        {
          key: 2,
          label: ' Custom ',
          mode: 'custom',
          pipeline_id: '',
          stages: [{ worker: 'subtitleconverter', options: { langs: undefined, workers: 4 } }],
        },
        'Fallback',
      ),
    ).toEqual({
      label: 'Custom',
      stages: [{ worker: 'subtitleconverter', options: { workers: 4 } }],
    });
  });
});
