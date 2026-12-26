import { derived, writable } from 'svelte/store';
import { navigate, route } from './router';
import type { AppState, CompareRequest } from './types';

export const appState = writable<AppState | null>(null);
export const connectionError = writable<string | null>(null);
export const compareRequest = derived(route, ($route) => $route.compare);
export const pendingPreviewSession = writable<string | null>(null);

export function openCompare(request: CompareRequest): void {
  navigate({
    compare: {
      left: request.left,
      right: request.right,
      leftLabel: request.leftLabel,
      rightLabel: request.rightLabel,
      leftOffset: request.leftOffset ?? 0,
      rightOffset: request.rightOffset ?? 0,
    },
  });
}

export function closeCompare(): void {
  navigate({ compare: null }, { replace: true });
}

export function connectEvents(): () => void {
  const source = new EventSource('/api/events');
  let opened = false;
  source.addEventListener('state', (event) => {
    opened = true;
    connectionError.set(null);
    try {
      appState.set(JSON.parse((event as MessageEvent).data));
    } catch {
      // Ignore malformed frames; the next frame retries.
    }
  });
  source.onerror = () => {
    connectionError.set(
      opened
        ? 'Connection to the server was lost. Reconnecting…'
        : 'Waiting for server connection…',
    );
  };
  source.onopen = () => {
    opened = true;
    connectionError.set(null);
  };
  return () => source.close();
}
