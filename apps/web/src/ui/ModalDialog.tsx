import { useEffect, useId, useRef, type KeyboardEventHandler, type ReactNode } from 'react';

export type ModalDialogSize = 'sm' | 'md' | 'lg' | 'xl';

export type ViewSurfaceRole = 'workbench' | 'reading' | 'canvas';

export type ModalDialogProps = {
  title: ReactNode;
  size?: ModalDialogSize;
  busy?: boolean;
  onClose: () => void;
  onKeyDown?: KeyboardEventHandler<HTMLDialogElement>;
  className?: string;
  viewSurface?: ViewSurfaceRole;
  headerExtra?: ReactNode;
  footer?: ReactNode;
  unwrappedBody?: boolean;
  'aria-label'?: string;
  children: ReactNode;
};

export function ModalDialog({
  title,
  size = 'md',
  busy = false,
  onClose,
  onKeyDown,
  className,
  viewSurface,
  headerExtra,
  footer,
  unwrappedBody = false,
  'aria-label': ariaLabel,
  children,
}: ModalDialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    const previous = document.activeElement;
    const dialog = ref.current;
    if (!dialog) return;
    if (!dialog.open) dialog.showModal();
    const handleClose = () => onCloseRef.current();
    dialog.addEventListener('close', handleClose);
    return () => {
      dialog.removeEventListener('close', handleClose);
      if (dialog.open) dialog.close();
      if (previous instanceof HTMLElement && document.contains(previous)) previous.focus();
    };
  }, []);

  const classes = ['ui-dialog', `ui-dialog--${size}`, className].filter(Boolean).join(' ');

  return (
    <dialog
      ref={ref}
      className={classes}
      data-card-surface="panel"
      data-view-surface={viewSurface}
      aria-labelledby={ariaLabel ? undefined : titleId}
      aria-label={ariaLabel}
      onKeyDown={onKeyDown}
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onClose();
      }}
      onClick={(event) => {
        if (event.target === ref.current && !busy) onClose();
      }}
    >
      <header className="ui-dialog-header">
        <div className="ui-dialog-title-wrap">
          <h2 id={titleId}>{title}</h2>
          {headerExtra}
        </div>
        <button
          type="button"
          className="ui-dialog-close"
          aria-label="关闭"
          disabled={busy}
          onClick={onClose}
        >
          ×
        </button>
      </header>
      {unwrappedBody ? children : <div className="ui-dialog-body">{children}</div>}
      {footer ? <footer className="ui-dialog-footer">{footer}</footer> : null}
    </dialog>
  );
}
