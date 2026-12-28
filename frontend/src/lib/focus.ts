export const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  'summary',
  '[tabindex]:not([tabindex="-1"])',
  '[contenteditable="true"]',
].join(', ');

export function getFocusableElements(container: HTMLElement | null): HTMLElement[] {
  if (!container) return [];
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (element) =>
      element.tabIndex >= 0 &&
      element.getAttribute('aria-hidden') !== 'true' &&
      (element.offsetWidth > 0 || element.offsetHeight > 0 || element.getClientRects().length > 0),
  );
}

export function focusInitial(
  container: HTMLElement | null,
  preferred: string | null = null,
): void {
  if (!container) return;
  const preferredRoot = preferred ? container.querySelector<HTMLElement>(preferred) : null;
  const root = preferredRoot ?? container;
  const target =
    root.querySelector<HTMLElement>('[autofocus]') ??
    getFocusableElements(root)[0] ??
    container.querySelector<HTMLElement>(FOCUSABLE_SELECTOR) ??
    container;
  target.focus({ preventScroll: true });
}

export function trapTabKey(event: KeyboardEvent, container: HTMLElement | null): void {
  if (event.key !== 'Tab' || !container) return;
  const focusables = getFocusableElements(container);
  if (focusables.length === 0) {
    event.preventDefault();
    container.focus({ preventScroll: true });
    return;
  }
  const first = focusables[0];
  const last = focusables[focusables.length - 1];
  const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  if (event.shiftKey) {
    if (!active || !container.contains(active) || active === first || active === container) {
      event.preventDefault();
      last.focus({ preventScroll: true });
    }
  } else if (!active || !container.contains(active) || active === last) {
    event.preventDefault();
    first.focus({ preventScroll: true });
  }
}

export function restoreFocus(previous: HTMLElement | null): void {
  if (previous && previous.isConnected) {
    previous.focus({ preventScroll: true });
  }
}
