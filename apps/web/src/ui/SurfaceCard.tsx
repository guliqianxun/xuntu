import type { MouseEventHandler, ReactNode } from 'react';

export type SurfaceCardProps = {
  as?: 'div' | 'section' | 'article';
  tone?: 'default' | 'subtle' | 'accent';
  padding?: 'none' | 'sm' | 'md' | 'lg';
  interactive?: boolean;
  onClick?: MouseEventHandler<HTMLElement>;
  className?: string;
  children: ReactNode;
};

export function SurfaceCard({
  as = 'div',
  tone = 'default',
  padding = 'md',
  interactive = false,
  onClick,
  className,
  children,
}: SurfaceCardProps) {
  const classes = [
    'ui-surface-card',
    tone !== 'default' ? `ui-surface-card--${tone}` : '',
    `ui-surface-card--pad-${padding}`,
    interactive ? 'ui-surface-card--interactive' : '',
    className,
  ]
    .filter(Boolean)
    .join(' ');

  if (interactive && onClick) {
    return (
      <button type="button" className={classes} onClick={onClick}>
        {children}
      </button>
    );
  }

  const Tag = as;
  return (
    <Tag className={classes} onClick={onClick}>
      {children}
    </Tag>
  );
}

export type SectionBlockProps = {
  title: ReactNode;
  badge?: ReactNode;
  action?: ReactNode;
  className?: string;
  children: ReactNode;
};

export function SectionBlock({ title, badge, action, className, children }: SectionBlockProps) {
  const classes = ['ui-section', className].filter(Boolean).join(' ');
  return (
    <section className={classes}>
      <div className="ui-section-head">
        <div className="ui-section-head-lead">
          <h4>{title}</h4>
          {badge}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}
