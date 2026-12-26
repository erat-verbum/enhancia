import type { ExtraWindow, Settings, WeeklyWindow } from './types';

export const DAY_LABELS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

export type ScheduleTone = 'off' | 'open' | 'closed' | 'warn';

export interface ScheduleSummary {
  tone: ScheduleTone;
  label: string;
  detail: string;
}

interface WallTime {
  date: string;
  weekday: number;
  minutes: number;
  year: number;
  month: number;
  day: number;
}

interface WindowRange {
  start: number;
  end: number;
  startLabel: string;
  endLabel: string;
}

function parseMinutes(value: string): number | null {
  const match = /^(\d{1,2}):(\d{2})$/.exec(value.trim());
  if (!match) return null;
  const hours = Number(match[1]);
  const minutes = Number(match[2]);
  if (hours > 23 || minutes > 59) return null;
  return hours * 60 + minutes;
}

function parseRange(window: { start: string; end: string }): WindowRange | null {
  const start = parseMinutes(window.start);
  const end = parseMinutes(window.end);
  if (start === null || end === null || start === end) return null;
  return {
    start,
    end,
    startLabel: window.start.trim().slice(0, 5),
    endLabel: window.end.trim().slice(0, 5),
  };
}

function formatDateParts(year: number, month: number, day: number): string {
  return `${year}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
}

function addDays(parts: { year: number; month: number; day: number }, days: number) {
  const date = new Date(Date.UTC(parts.year, parts.month - 1, parts.day + days));
  return {
    year: date.getUTCFullYear(),
    month: date.getUTCMonth() + 1,
    day: date.getUTCDate(),
    date: `${date.getUTCFullYear()}-${String(date.getUTCMonth() + 1).padStart(2, '0')}-${String(date.getUTCDate()).padStart(2, '0')}`,
  };
}

function weekdayMon0(year: number, month: number, day: number): number {
  const jsDay = new Date(Date.UTC(year, month - 1, day)).getUTCDay();
  return (jsDay + 6) % 7;
}

function weekdayLabel(year: number, month: number, day: number): string {
  return DAY_LABELS[weekdayMon0(year, month, day)];
}

export function zonedWallTime(now: Date, timeZone: string): WallTime | null {
  try {
    const formatter = new Intl.DateTimeFormat('en-US', {
      timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
    });
    const parts = formatter.formatToParts(now);
    const get = (type: string) => parts.find((part) => part.type === type)?.value ?? '';
    const year = Number(get('year'));
    const month = Number(get('month'));
    const day = Number(get('day'));
    const hour = Number(get('hour'));
    const minute = Number(get('minute'));
    if (![year, month, day, hour, minute].every(Number.isFinite)) return null;
    return {
      date: formatDateParts(year, month, day),
      weekday: weekdayMon0(year, month, day),
      minutes: hour * 60 + minute,
      year,
      month,
      day,
    };
  } catch {
    return null;
  }
}

function weeklyActive(wall: WallTime, windows: WeeklyWindow[]): WindowRange | null {
  const previousDay = (wall.weekday + 6) % 7;
  for (const window of windows) {
    if (!Array.isArray(window.days) || !window.days.includes(wall.weekday) && !window.days.includes(previousDay)) {
      continue;
    }
    const range = parseRange(window);
    if (!range) continue;
    if (range.start < range.end) {
      if (window.days.includes(wall.weekday) && wall.minutes >= range.start && wall.minutes < range.end) {
        return range;
      }
    } else if (
      (window.days.includes(wall.weekday) && wall.minutes >= range.start) ||
      (window.days.includes(previousDay) && wall.minutes < range.end)
    ) {
      return range;
    }
  }
  return null;
}

function extraActive(wall: WallTime, windows: ExtraWindow[]): WindowRange | null {
  const previous = addDays(wall, -1).date;
  for (const window of windows) {
    const range = parseRange(window);
    if (!range) continue;
    if (range.start < range.end) {
      if (wall.date === window.date && wall.minutes >= range.start && wall.minutes < range.end) {
        return range;
      }
    } else if (
      (wall.date === window.date && wall.minutes >= range.start) ||
      (previous === window.date && wall.minutes < range.end)
    ) {
      return range;
    }
  }
  return null;
}

function activeWindow(settings: Settings, wall: WallTime): WindowRange | null {
  if (settings.skip_dates.includes(wall.date)) return null;
  return weeklyActive(wall, settings.weekly_windows) ?? extraActive(wall, settings.extra_windows);
}

function nextOpening(settings: Settings, wall: WallTime): {
  daysAway: number;
  dayLabel: string;
  date: string;
  range: WindowRange;
} | null {
  let best:
    | { daysAway: number; dayLabel: string; date: string; range: WindowRange; minutes: number }
    | null = null;
  const consider = (
    daysAway: number,
    dateParts: { year: number; month: number; day: number; date: string },
    range: WindowRange,
  ) => {
    if (settings.skip_dates.includes(dateParts.date)) return;
    const candidateMinutes = daysAway * 24 * 60 + range.start;
    if (candidateMinutes <= wall.minutes) return;
    const dayLabel = daysAway === 0
      ? 'Today'
      : daysAway === 1
        ? 'Tomorrow'
        : weekdayLabel(dateParts.year, dateParts.month, dateParts.day);
    const dateLabel = `${dateParts.year}-${String(dateParts.month).padStart(2, '0')}-${String(dateParts.day).padStart(2, '0')}`;
    if (
      !best ||
      candidateMinutes < best.minutes
    ) {
      best = { daysAway, dayLabel, date: dateLabel, range, minutes: candidateMinutes };
    }
  };
  const searchDays = 8;
  for (const window of settings.weekly_windows) {
    if (!Array.isArray(window.days) || window.days.length === 0) continue;
    const range = parseRange(window);
    if (!range) continue;
    for (let daysAway = 0; daysAway <= searchDays; daysAway += 1) {
      const parts = addDays(wall, daysAway);
      if (!window.days.includes(weekdayMon0(parts.year, parts.month, parts.day))) continue;
      consider(daysAway, parts, range);
    }
  }
  for (const window of settings.extra_windows) {
    const range = parseRange(window);
    if (!range || !/^\d{4}-\d{2}-\d{2}$/.test(window.date)) continue;
    const [year, month, day] = window.date.split('-').map(Number);
    const candidate = Date.UTC(year, month - 1, day);
    const today = Date.UTC(wall.year, wall.month - 1, wall.day);
    const daysAway = Math.round((candidate - today) / 86_400_000);
    if (daysAway < 0 || daysAway > searchDays) continue;
    consider(daysAway, { year, month, day, date: window.date }, range);
  }
  if (!best) return null;
  return best as { daysAway: number; dayLabel: string; date: string; range: WindowRange };
}

export function describeSchedule(settings: Settings, now = new Date()): ScheduleSummary {
  if (!settings.schedule_enabled) {
    return {
      tone: 'off',
      label: 'Schedule disabled',
      detail: 'Normal-queue stages can run at any time.',
    };
  }
  const hasValidWindow =
    settings.weekly_windows.some((window) => parseRange(window) !== null) ||
    settings.extra_windows.some((window) => parseRange(window) !== null);
  if (!hasValidWindow) {
    return {
      tone: 'warn',
      label: 'No windows defined',
      detail: 'Add a weekly or one-off window, or disable the schedule.',
    };
  }
  const wall = zonedWallTime(now, settings.timezone);
  if (!wall) {
    return {
      tone: 'warn',
      label: 'Unknown timezone',
      detail: 'Use a valid IANA timezone such as Europe/Madrid or UTC.',
    };
  }
  const active = activeWindow(settings, wall);
  if (active) {
    return {
      tone: 'open',
      label: 'Open now',
      detail: `Window runs ${active.startLabel}–${active.endLabel} (${settings.timezone}).`,
    };
  }
  const next = nextOpening(settings, wall);
  if (!next) {
    return {
      tone: 'closed',
      label: 'Closed now',
      detail: `No opening in the next ${settings.timezone} week.`,
    };
  }
  const range = next.range.start < next.range.end
    ? `${next.range.startLabel}–${next.range.endLabel}`
    : `${next.range.startLabel}–${next.range.endLabel} (next day)`;
  return {
    tone: 'closed',
    label: 'Closed now',
    detail: `Next opens ${next.dayLabel} at ${next.range.startLabel} (${range}, ${settings.timezone}).`,
  };
}
