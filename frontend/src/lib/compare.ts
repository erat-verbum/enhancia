import { basename, formatClock, pipelineTechnicalName } from './format';
import type { AppState, Item } from './types';

export interface CompareOption {
  key: string;
  relpath: string;
  label: string;
  offset: number;
}

export function pipelineDisplayName(item: Item): string {
  if (!item.pipeline_snapshot.pipeline_id) return 'Custom stages';
  const snapshot = item.pipeline_snapshot;
  return snapshot.display_name?.trim() || pipelineTechnicalName(snapshot);
}

export function buildCompareOptions(state: AppState): CompareOption[] {
  const entries: CompareOption[] = [];
  const seen = new Set<string>();
  const add = (relpath: string, label: string, offset: number) => {
    const key = `${relpath}|${offset}`;
    if (!relpath || seen.has(key)) return;
    seen.add(key);
    entries.push({ key, relpath, label, offset });
  };
  for (const session of state.preview_sessions) {
    if (
      (!session.source_url && !session.source_jellyfin_id) ||
      session.clip_status === 'ready'
    ) {
      add(
        session.source_relpath,
        `Source @ ${formatClock(session.timestamp)} — ${basename(session.source_relpath)}`,
        session.timestamp,
      );
    }
    for (const candidate of session.candidates) {
      const item = state.items.find((entry) => entry.id === candidate.item_id);
      if (item && item.status === 'completed') {
        add(
          item.output_relpath,
          `Preview render: ${candidate.label} — ${pipelineDisplayName(item)}`,
          0,
        );
      }
    }
  }
  for (const item of state.items.filter((entry) => entry.kind === 'full')) {
    if (item.status !== 'downloading') {
      add(item.source_relpath, `Source — ${item.label}`, 0);
    }
    if (item.status === 'completed') {
      add(
        item.output_relpath,
        `Output — ${item.label} (${pipelineDisplayName(item)})`,
        0,
      );
    }
  }
  return entries;
}
