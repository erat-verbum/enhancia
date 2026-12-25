import { describe, expect, it } from 'vitest';
import { basename, formatBytes, formatClock, formatDuration, isTerminal, statusLabel } from './format';
import { cleanStages } from './api';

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

  it('labels statuses', () => {
    expect(statusLabel('waiting_schedule')).toBe('waiting schedule');
    expect(isTerminal('completed')).toBe(true);
    expect(isTerminal('running')).toBe(false);
  });

  it('cleans undefined optional options from stages before sending to the API', () => {
    const stages = cleanStages([
      { worker: 'subtitleconverter', window_restricted: false, options: { langs: undefined, workers: 8 } },
    ]);
    expect(stages).toEqual([
      { worker: 'subtitleconverter', window_restricted: false, options: { workers: 8 } },
    ]);
  });
});
