import type { ReactNode } from 'react';
import { ModalDialog, type ModalDialogSize, type ViewSurfaceRole } from '../ui';
import '../ui/library-dialog.css';

export function LibraryDialog({
  title,
  busy = false,
  onClose,
  children,
  className = '',
  size = 'md',
  viewSurface,
}: {
  title: string;
  busy?: boolean;
  onClose: () => void;
  children: ReactNode;
  className?: string;
  size?: ModalDialogSize;
  viewSurface?: ViewSurfaceRole;
}) {
  return (
    <ModalDialog
      title={title}
      size={size}
      busy={busy}
      onClose={onClose}
      viewSurface={viewSurface}
      className={`library-dialog ${className}`.trim()}
    >
      {children}
    </ModalDialog>
  );
}
