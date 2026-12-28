import { describe, expect, it } from 'vitest';
import { describeSchedule } from './schedule';
import type { Settings } from './types';

const base: Settings = {
  timezone: 'UTC',
  schedule_enabled: false,
  weekly_windows: [],
  skip_dates: [],
  extra_windows: [],
  inter_stage_delay_seconds: 0,
  workers: {},
  jellyfin: { url: '', api_key: '' },
};

function settings(overrides: Partial<Settings>): Settings {
  return { ...base, ...overrides };
}

describe('describeSchedule', () => {
  it('reports disabled schedules', () => {
    const summary = describeSchedule(settings({}), new Date('2026-01-05T12:00:00Z'));
    expect(summary.tone).toBe('off');
    expect(summary.label).toBe('Schedule disabled');
  });

  it('warns when enabled without windows', () => {
    const summary = describeSchedule(
      settings({ schedule_enabled: true, weekly_windows: [] }),
      new Date('2026-01-05T12:00:00Z'),
    );
    expect(summary.tone).toBe('warn');
    expect(summary.label).toBe('No windows defined');
  });

  it('reports open and closed weekly windows with next opening', () => {
    const config = settings({
      schedule_enabled: true,
      weekly_windows: [{ days: [0], start: '09:00', end: '17:00' }],
    });
    const open = describeSchedule(config, new Date('2026-01-05T12:00:00Z'));
    expect(open.tone).toBe('open');
    expect(open.detail).toContain('09:00–17:00');

    const closed = describeSchedule(config, new Date('2026-01-04T18:00:00Z'));
    expect(closed.tone).toBe('closed');
    expect(closed.detail).toContain('Next window opens Tomorrow at 09:00');
  });

  it('handles crossing-midnight windows and skip dates', () => {
    const config = settings({
      schedule_enabled: true,
      weekly_windows: [{ days: [0], start: '23:00', end: '07:00' }],
    });
    expect(describeSchedule(config, new Date('2026-01-06T03:00:00Z')).tone).toBe('open');
    const closed = describeSchedule(config, new Date('2026-01-05T12:00:00Z'));
    expect(closed.detail).toContain('Next window opens Today at 23:00');
    expect(closed.detail).toContain('next day');

    const skipped = settings({
      ...config,
      skip_dates: ['2026-01-05'],
    });
    const afterSkip = describeSchedule(skipped, new Date('2026-01-05T12:00:00Z'));
    expect(afterSkip.detail).toContain('Next window opens Mon at 23:00');
  });

  it('applies the configured timezone', () => {
    const config = settings({
      timezone: 'America/New_York',
      schedule_enabled: true,
      weekly_windows: [{ days: [0], start: '09:00', end: '10:00' }],
    });
    expect(describeSchedule(config, new Date('2026-01-05T14:30:00Z')).tone).toBe('open');
    expect(describeSchedule(config, new Date('2026-01-05T15:30:00Z')).tone).toBe('closed');
  });

  it('includes one-off windows in next opening', () => {
    const config = settings({
      schedule_enabled: true,
      extra_windows: [{ date: '2026-01-07', start: '18:00', end: '20:00' }],
    });
    const summary = describeSchedule(config, new Date('2026-01-05T12:00:00Z'));
    expect(summary.detail).toContain('Next window opens Wed at 18:00');
  });

  it('mentions the timezone when no window opens in the next week', () => {
    const summary = describeSchedule(
      settings({
        schedule_enabled: true,
        weekly_windows: [{ days: [], start: '09:00', end: '17:00' }],
      }),
      new Date('2026-01-05T12:00:00Z'),
    );
    expect(summary.tone).toBe('closed');
    expect(summary.detail).toBe('No window opens in the next week (UTC).');
  });

  it('warns about an invalid timezone', () => {
    const summary = describeSchedule(
      settings({
        timezone: 'Mars/Olympus',
        schedule_enabled: true,
        weekly_windows: [{ days: [0], start: '09:00', end: '17:00' }],
      }),
      new Date('2026-01-05T12:00:00Z'),
    );
    expect(summary.tone).toBe('warn');
    expect(summary.label).toBe('Unknown timezone');
  });
});
