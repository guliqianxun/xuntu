import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { HIGHLIGHT_COLORS } from './highlight-editor-state';
import { ReaderSplitLayout } from './ReaderSplitLayout';
import { readerShortcutAction } from './reader-shortcuts';

/** Where a document that takes highlights is read: the PDF pages, or the flowing article. */
const DOCUMENT_SELECTOR = '.paper-reader-canvas, .web-reader-scroll';

export type ReaderShortcutState = {
  hasSelection: boolean;
  /** True while a two-step keyboard range selection (e.g. second code line) still awaits `Enter`. */
  yieldEnterToSelectionTrigger?: boolean;
  canSave?: boolean;
  canHighlight: boolean;
  canEdit?: boolean;
  canDelete?: boolean;
  canTranslate: boolean;
  canKeepGloss: boolean;
  canCancel: boolean;
};

export type ReaderShortcutWiring = ReaderShortcutState & {
  active: boolean;
  /** Optional event-time snapshot (e.g. reading live `window.getSelection()` or save refs). */
  resolve?: () => Partial<ReaderShortcutState>;
  onSave?: () => void;
  onHighlight: (color: string) => void;
  onToggleNotes: () => void;
  onTranslate: () => void;
  onLookup: () => void;
  onKeepGloss: () => void;
  onComment: () => void;
  onEdit?: () => void;
  onDelete?: () => void;
  onCancel: () => void;
};

/** Focuses the reading surface before drag selection starts without stealing interactive controls. */
export function focusReaderPane(event: React.PointerEvent<HTMLElement>) {
  if (event.button !== undefined && event.button !== 0) return;
  const target = event.target instanceof HTMLElement ? event.target : null;
  if (
    target?.closest(
      'input, textarea, select, button, a, [contenteditable]:not([contenteditable="false"])',
    )
  )
    return;
  event.currentTarget.focus({ preventScroll: true });
}

/** Transient status hint shared by both readers; auto-clears after `timeoutMs`. */
export function useReaderMessage(timeoutMs = 3500) {
  const [message, setMessage] = useState('');
  useEffect(() => {
    if (!message) return;
    const timer = window.setTimeout(() => setMessage(''), timeoutMs);
    return () => window.clearTimeout(timer);
  }, [message, timeoutMs]);
  return [message, setMessage] as const;
}

/** Closes the covering sidebar after an in-document jump on narrow screens (<= 900px). */
export function closeSidebarOnNarrow(
  onClose: () => void,
  width = typeof window !== 'undefined' ? window.innerWidth : 1280,
) {
  if (width <= 900) onClose();
}

function runReaderShortcut(
  rawShortcuts: ReaderShortcutWiring,
  input: {
    key: string;
    ctrlKey: boolean;
    metaKey: boolean;
    altKey: boolean;
    shiftKey: boolean;
    repeat: boolean;
    composing: boolean;
    defaultPrevented: boolean;
    target: EventTarget | null;
    inReader: boolean;
    preventDefault: () => void;
  },
) {
  const shortcuts = rawShortcuts.resolve
    ? { ...rawShortcuts, ...rawShortcuts.resolve() }
    : rawShortcuts;
  const target =
    typeof HTMLElement !== 'undefined' && input.target instanceof HTMLElement ? input.target : null;
  const editing = !!target?.closest(
    'input, textarea, select, [contenteditable]:not([contenteditable="false"])',
  );
  // Code-line numbers and block anchor buttons sit in the reading canvas to select lines/blocks.
  // Yield `Enter` to them when no selection is active or while awaiting the second line of a range,
  // while 1-5 / H / T / F / L / Delete / [ / ] / Esc always reach the reader even before blur.
  const selectionTrigger = !!target?.closest(
    '.web-code-lineno, [data-web-selection-ignore="true"]',
  );
  const bypassInteractive =
    selectionTrigger &&
    ((shortcuts.hasSelection &&
      !(input.key === 'Enter' && shortcuts.yieldEnterToSelectionTrigger)) ||
      input.key !== 'Enter');
  const interactive =
    !bypassInteractive &&
    !!target?.closest('button, a, [role="button"], [role="separator"], summary');

  // A deleted highlight cannot be brought back, so deleting needs the caret in the document. On
  // <body> it may just have fallen out of a box being typed in; in the sidebar it is on a board.
  const inDocument = !!target?.closest(DOCUMENT_SELECTOR);

  const action = readerShortcutAction({
    key: input.key,
    ctrl: input.ctrlKey,
    meta: input.metaKey,
    alt: input.altKey,
    shift: input.shiftKey,
    repeat: input.repeat,
    composing: input.composing,
    prevented: input.defaultPrevented,
    active: shortcuts.active,
    inReader: input.inReader,
    editing,
    interactive,
    canSave: Boolean(shortcuts.canSave && shortcuts.onSave),
    canHighlight: shortcuts.canHighlight,
    canEdit: Boolean(shortcuts.canEdit && shortcuts.onEdit),
    canDelete: Boolean(inDocument && shortcuts.canDelete && shortcuts.onDelete),
    hasTextSelection: shortcuts.hasSelection,
    canTranslate: shortcuts.canTranslate,
    canKeepGloss: shortcuts.canKeepGloss,
    canCancel: shortcuts.canCancel,
  });
  if (!action) return false;
  input.preventDefault();
  if (action === 'save') shortcuts.onSave?.();
  else if (action === 'highlight') shortcuts.onHighlight(HIGHLIGHT_COLORS[0].color);
  else if (action.startsWith('highlight-')) {
    const color = HIGHLIGHT_COLORS[Number(action.slice(-1)) - 1]?.color;
    if (color) shortcuts.onHighlight(color);
  } else if (action === 'toggle-notes') shortcuts.onToggleNotes();
  else if (action === 'translate') shortcuts.onTranslate();
  else if (action === 'lookup') shortcuts.onLookup();
  else if (action === 'keep-gloss') shortcuts.onKeepGloss();
  else if (action === 'comment') shortcuts.onComment();
  else if (action === 'edit') shortcuts.onEdit?.();
  else if (action === 'delete') shortcuts.onDelete?.();
  else if (action === 'cancel') shortcuts.onCancel();
  return true;
}

/**
 * The single outer reading shell shared by PDF and flowing documents (#73 Phase 2):
 * unified keyboard shortcuts, navigation-blocked lifecycle cleanup, toolbar & banner slots,
 * and the `ReaderSplitLayout` + sidebar `<aside>` skeleton.
 */
export function ReaderShell({
  paperId,
  className,
  label,
  sidebarLabel,
  notesOpen,
  onCloseNotes,
  navigationBlocked = false,
  onNavigationBlockedChange,
  shortcuts,
  toolbar,
  banners,
  sidebar,
  overlays,
  children,
}: {
  paperId: string;
  className?: string;
  label: string;
  sidebarLabel: string;
  notesOpen: boolean;
  onCloseNotes: () => void;
  navigationBlocked?: boolean;
  onNavigationBlockedChange?: (blocked: boolean) => void;
  shortcuts?: ReaderShortcutWiring;
  toolbar: ReactNode;
  banners?: ReactNode;
  sidebar: ReactNode;
  overlays?: ReactNode;
  children: ReactNode;
}) {
  useLayoutEffect(() => {
    if (!onNavigationBlockedChange) return;
    onNavigationBlockedChange(navigationBlocked);
    return () => onNavigationBlockedChange(false);
  }, [navigationBlocked, onNavigationBlockedChange]);

  const shortcutsRef = useRef(shortcuts);
  shortcutsRef.current = shortcuts;
  const active = Boolean(shortcuts?.active);

  useEffect(() => {
    if (!active || typeof window === 'undefined' || typeof window.addEventListener !== 'function')
      return;
    // Right after opening or after a selection popover unmounts, focus may rest on <body>.
    // Dispatch reader shortcuts from <body> only when no modal dialog or open popover owns keys.
    const onWindowKeyDown = (event: KeyboardEvent) => {
      const live = shortcutsRef.current;
      if (!live?.active) return;
      const doc = typeof document !== 'undefined' ? document : null;
      if (!doc || (event.target !== doc.body && event.target !== doc.documentElement)) return;
      if (doc.querySelector?.('dialog[open], [popover]:popover-open')) return;
      runReaderShortcut(live, {
        key: event.key,
        ctrlKey: event.ctrlKey,
        metaKey: event.metaKey,
        altKey: event.altKey,
        shiftKey: event.shiftKey,
        repeat: event.repeat,
        composing: Boolean(event.isComposing || event.keyCode === 229),
        defaultPrevented: event.defaultPrevented,
        target: event.target,
        inReader: true,
        preventDefault: () => event.preventDefault(),
      });
    };
    window.addEventListener('keydown', onWindowKeyDown);
    return () => window.removeEventListener('keydown', onWindowKeyDown);
  }, [active]);

  const panelId = `paper-notes-${paperId}`;

  return (
    <section
      className={className ? `paper-reader ${className}` : 'paper-reader'}
      data-view-surface="reading"
      aria-label={label}
      onKeyDown={(event) => {
        if (!shortcuts) return;
        runReaderShortcut(shortcuts, {
          key: event.key,
          ctrlKey: event.ctrlKey,
          metaKey: event.metaKey,
          altKey: event.altKey,
          shiftKey: event.shiftKey,
          repeat: event.repeat,
          composing: Boolean(event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229),
          defaultPrevented: event.defaultPrevented,
          target: event.target,
          inReader: Boolean(event.target && event.currentTarget.contains(event.target as Node)),
          preventDefault: () => event.preventDefault(),
        });
      }}
    >
      {toolbar}
      {banners}
      <ReaderSplitLayout open={notesOpen} panelId={panelId} onClose={onCloseNotes}>
        {children}
        <aside
          id={panelId}
          className="paper-reader-notes reading-guide"
          hidden={!notesOpen}
          aria-label={sidebarLabel}
        >
          {sidebar}
        </aside>
      </ReaderSplitLayout>
      {overlays}
    </section>
  );
}
