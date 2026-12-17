/**
 * Where an anchored popover goes in a browser without CSS anchor positioning: under its trigger,
 * right edges aligned, kept inside the window.
 */
export function syncInboxPopoverPosition(
  popoverEl: HTMLElement | null,
  triggerEl: HTMLElement | null,
  estWidth = 236,
  estHeight = 310,
): void {
  if (!popoverEl || !triggerEl) return;
  const rect = triggerEl.getBoundingClientRect();
  const clampedWidth = Math.min(estWidth, Math.max(160, window.innerWidth - 16));
  const maxLeft = Math.max(8, window.innerWidth - clampedWidth - 8);
  const left = Math.max(8, Math.min(rect.right - clampedWidth, maxLeft));
  const preferBottom = rect.bottom + 6;
  const top =
    preferBottom + estHeight <= window.innerHeight - 8
      ? preferBottom
      : Math.max(8, rect.top - estHeight - 6);
  popoverEl.style.setProperty('--popover-left', `${Math.round(left)}px`);
  popoverEl.style.setProperty('--popover-top', `${Math.round(top)}px`);
}
