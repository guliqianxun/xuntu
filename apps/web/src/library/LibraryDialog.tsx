import type { ReactNode } from 'react';
import { ModalDialog, type ModalDialogSize } from '../ui';

export function LibraryDialog({
  title,
  busy = false,
  onClose,
  children,
  className = '',
  size = 'md',
}: {
  title: string;
  busy?: boolean;
  onClose: () => void;
  children: ReactNode;
  className?: string;
  size?: ModalDialogSize;
}) {
  return (
    <ModalDialog
      title={title}
      size={size}
      busy={busy}
      onClose={onClose}
      className={`library-dialog ${className}`.trim()}
    >
      {children}
    </ModalDialog>
  );
}
