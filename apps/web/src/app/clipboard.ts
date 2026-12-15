/**
 * Plain-text clipboard helpers that work across:
 * - Secure contexts (HTTPS / localhost / Electron) via Async Clipboard API
 * - Async fetch-then-copy flows (preserves transient user activation via ClipboardItem Promise<Blob>)
 * - Non-secure HTTP LAN origins (where navigator.clipboard is undefined) via execCommand('copy')
 * - Top-layer native <dialog> modals (mounts fallback textarea inside the open dialog)
 */

function findFallbackMountRoot(): HTMLElement | null {
  if (typeof document === 'undefined') return null;
  if (typeof document.querySelectorAll === 'function') {
    const openDialogs = document.querySelectorAll<HTMLElement>('dialog[open]');
    if (openDialogs.length > 0) {
      return openDialogs[openDialogs.length - 1];
    }
  }
  return document.body ?? null;
}

export function legacyExecCopyText(text: string): boolean {
  if (typeof document === 'undefined' || !text) return false;
  const mountRoot = findFallbackMountRoot();
  if (!mountRoot) return false;

  const previousActive =
    typeof HTMLElement !== 'undefined' && document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null;
  const textarea = document.createElement('textarea');
  textarea.value = text;
  textarea.setAttribute('readonly', '');
  textarea.setAttribute('aria-hidden', 'true');
  textarea.style.position = 'fixed';
  textarea.style.top = '0';
  textarea.style.left = '0';
  textarea.style.width = '2em';
  textarea.style.height = '2em';
  textarea.style.padding = '0';
  textarea.style.border = '0';
  textarea.style.outline = '0';
  textarea.style.boxShadow = 'none';
  textarea.style.background = 'transparent';
  textarea.style.opacity = '0';
  textarea.style.fontSize = '16px';
  textarea.style.pointerEvents = 'none';

  mountRoot.appendChild(textarea);
  try {
    textarea.focus({ preventScroll: true });
    textarea.select();
    textarea.setSelectionRange?.(0, text.length);
    return typeof document.execCommand === 'function' ? document.execCommand('copy') : false;
  } catch {
    return false;
  } finally {
    textarea.remove();
    try {
      previousActive?.focus({ preventScroll: true });
    } catch {
      // Ignore focus restoration failures when previous element was detached.
    }
  }
}

export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (!text) return false;
  if (typeof navigator !== 'undefined' && typeof navigator.clipboard?.writeText === 'function') {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall through to execCommand fallback (e.g. lost focus or non-granted clipboard permission).
    }
  }
  return legacyExecCopyText(text);
}

/**
 * Copy text produced asynchronously (e.g. fetching `/bibtex`) while keeping user activation alive
 * across the network hop whenever `ClipboardItem` accepts a `Promise<Blob>`.
 */
export async function copyAsyncTextToClipboard(
  loadText: () => Promise<string>,
): Promise<{ copied: boolean; text: string }> {
  let hasResolved = false;
  let resolvedText = '';

  const textPromise = Promise.resolve().then(async () => {
    const value = await loadText();
    hasResolved = true;
    resolvedText = value;
    return value;
  });

  if (
    typeof navigator !== 'undefined' &&
    typeof navigator.clipboard?.write === 'function' &&
    typeof ClipboardItem !== 'undefined' &&
    typeof Blob !== 'undefined'
  ) {
    try {
      const blobPromise = textPromise.then((value) => {
        if (!value) throw new Error('EMPTY_CLIPBOARD_TEXT');
        return new Blob([value], { type: 'text/plain' });
      });
      blobPromise.catch(() => undefined);
      await navigator.clipboard.write([new ClipboardItem({ 'text/plain': blobPromise })]);
      const finalText = hasResolved ? resolvedText : await textPromise;
      return { copied: Boolean(finalText), text: finalText };
    } catch (err) {
      // Surface real fetch/API errors immediately rather than treating them as clipboard failures.
      if (!hasResolved) {
        resolvedText = await textPromise;
        hasResolved = true;
      }
      if (err instanceof Error && err.message === 'EMPTY_CLIPBOARD_TEXT') {
        return { copied: false, text: '' };
      }
      // Otherwise ClipboardItem with Promise<Blob> failed (e.g. Firefox); fall through below.
    }
  }

  const finalText = hasResolved ? resolvedText : await textPromise;
  if (!finalText) return { copied: false, text: '' };
  const copied = await copyTextToClipboard(finalText);
  return { copied, text: finalText };
}
