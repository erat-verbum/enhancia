import { writable } from 'svelte/store';
import type { AppState, CompareRequest } from './types';

export const appState = writable<AppState | null>(null);
export const connectionError = writable<string | null>(null);
export const compareRequest = writable<CompareRequest | null>(null);
export const activeView = writable<string>('pipelines');

export function openCompare(request: CompareRequest): void {
  compareRequest.set(request);
}

export function closeCompare(): void {
  compareRequest.set(null);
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
