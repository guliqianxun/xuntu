import type { ReactNode } from 'react';

export type NoticeBannerProps = {
  tone?: 'info' | 'ok' | 'warn' | 'danger';
  role?: 'status' | 'alert';
  action?: ReactNode;
  className?: string;
  children: ReactNode;
};

export function NoticeBanner({
  tone = 'info',
  role,
  action,
  className,
  children,
}: NoticeBannerProps) {
  const effectiveRole = role ?? (tone === 'danger' ? 'alert' : 'status');
  const classes = ['ui-banner', `ui-banner--${tone}`, className].filter(Boolean).join(' ');
  return (
    <div className={classes} role={effectiveRole}>
      <div className="ui-banner-content">{children}</div>
      {action ? <div className="ui-banner-actions">{action}</div> : null}
    </div>
  );
}

export type EmptyStateProps = {
  title: ReactNode;
  action?: ReactNode;
  compact?: boolean;
  className?: string;
};

export function EmptyState({ title, action, compact = false, className }: EmptyStateProps) {
  const classes = ['ui-empty-state', compact ? 'ui-empty-state--compact' : '', className]
    .filter(Boolean)
    .join(' ');
  return (
    <div className={classes}>
      <p>{title}</p>
      {action}
    </div>
  );
}
