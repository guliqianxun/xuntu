import type { ReactNode } from 'react';

export type BadgeTone = 'neutral' | 'accent' | 'ok' | 'warn' | 'danger' | 'info' | 'purple';

export type BadgeProps = {
  tone?: BadgeTone;
  size?: 'xs' | 'sm';
  title?: string;
  className?: string;
  children: ReactNode;
};

export function Badge({ tone = 'neutral', size = 'xs', title, className, children }: BadgeProps) {
  const classes = ['ui-badge', `ui-badge--${tone}`, `ui-badge--${size}`, className]
    .filter(Boolean)
    .join(' ');
  return (
    <span className={classes} title={title}>
      {children}
    </span>
  );
}

export type FormatBadgeProps = {
  label: string;
  kindClassName?: string;
  mini?: boolean;
  className?: string;
};

export function FormatBadge({ label, kindClassName, mini = false, className }: FormatBadgeProps) {
  const classes = ['ui-format-badge', mini ? 'is-mini' : '', kindClassName, className]
    .filter(Boolean)
    .join(' ');
  return (
    <span className={classes} aria-hidden="true">
      {label}
    </span>
  );
}
