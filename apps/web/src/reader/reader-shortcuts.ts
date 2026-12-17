type ShortcutContext = {
  key: string;
  ctrl: boolean;
  meta: boolean;
  alt: boolean;
  shift: boolean;
  repeat: boolean;
  composing: boolean;
  prevented: boolean;
  active: boolean;
  inReader: boolean;
  editing: boolean;
  interactive: boolean;
  canSave: boolean;
  canHighlight: boolean;
  canEdit: boolean;
  canDelete: boolean;
  hasTextSelection: boolean;
  canCancel: boolean;
  canTranslate?: boolean;
  canKeepGloss?: boolean;
};

/** Decide before preventing defaults: text editing and other controls keep their own keys. */
export function readerShortcutAction(context: ShortcutContext) {
  const c = context;
  if (!c.active || !c.inReader || c.repeat || c.composing || c.prevented || c.alt || c.shift)
    return null;
  if (c.ctrl || c.meta)
    return c.ctrl !== c.meta && c.key.toLowerCase() === 's' && c.canSave ? 'save' : null;
  if (c.editing) return null;
  if (c.key === 'Escape' && c.canCancel) return 'cancel';
  if (c.interactive) return null;
  if (c.key === '[' || c.key === ']') return 'toggle-notes';
  if (c.key.toLowerCase() === 't' && c.canTranslate) return 'translate';
  if (c.key.toLowerCase() === 'f' && c.canTranslate) return 'lookup';
  if (c.key.toLowerCase() === 'l' && c.canKeepGloss) return 'keep-gloss';
  if (c.key.toLowerCase() === 'h' && c.canHighlight) return 'highlight';
  if (['1', '2', '3', '4', '5'].includes(c.key) && c.canHighlight) {
    return `highlight-${c.key}` as
      'highlight-1' | 'highlight-2' | 'highlight-3' | 'highlight-4' | 'highlight-5';
  }
  if (c.key === 'Enter' && c.canHighlight) return 'comment';
  if (c.key === 'Enter' && c.canEdit && !c.hasTextSelection) return 'edit';
  if ((c.key === 'Delete' || c.key === 'Backspace') && c.canDelete && !c.hasTextSelection)
    return 'delete';
  return null;
}
