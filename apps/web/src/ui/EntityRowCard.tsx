import { useRef, type DragEvent, type ReactNode } from 'react';

export type EntityRowCardProps = {
  as?: 'article' | 'li' | 'div';
  selectable?: boolean;
  selected?: boolean;
  muted?: boolean;
  highlighted?: boolean;
  warn?: boolean;
  expanded?: boolean;
  draggable?: boolean;
  onDragStart?: (event: DragEvent<HTMLElement>) => void;
  onDragEnd?: (event: DragEvent<HTMLElement>) => void;
  checkboxAriaLabel?: string;
  checkboxTitle?: string;
  checked?: boolean;
  onToggleCheck?: (shiftKey?: boolean) => void;
  badge: ReactNode;
  title?: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  expandedContent?: ReactNode;
  className?: string;
  id?: string;
  'data-paper-id'?: string;
  children?: ReactNode;
};

export function EntityRowCard({
  as = 'article',
  selectable = true,
  selected = false,
  muted = false,
  highlighted = false,
  warn = false,
  expanded = false,
  draggable = false,
  onDragStart,
  onDragEnd,
  checkboxAriaLabel = '选择条目',
  checkboxTitle,
  checked = false,
  onToggleCheck,
  badge,
  title,
  subtitle,
  actions,
  expandedContent,
  className,
  id,
  'data-paper-id': dataPaperId,
  children,
}: EntityRowCardProps) {
  const Tag = as;
  const shiftPressedRef = useRef(false);
  const classes = [
    'ui-entity-card',
    selected ? 'is-selected' : '',
    muted ? 'is-muted' : '',
    highlighted ? 'is-highlighted' : '',
    warn ? 'is-warn' : '',
    expanded ? 'is-expanded' : '',
    draggable ? 'is-draggable' : '',
    className,
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <Tag
      className={classes}
      id={id}
      data-paper-id={dataPaperId}
      draggable={draggable || undefined}
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
    >
      <div className={selectable ? 'ui-entity-row' : 'ui-entity-row is-no-check'}>
        {selectable ? (
          <div className="ui-entity-check">
            <input
              type="checkbox"
              className="paper-compare-checkbox"
              aria-label={checkboxAriaLabel}
              title={checkboxTitle}
              checked={checked}
              onClick={(event) => {
                shiftPressedRef.current = event.shiftKey;
              }}
              onChange={() => {
                const isShift = shiftPressedRef.current;
                shiftPressedRef.current = false;
                onToggleCheck?.(isShift);
              }}
            />
          </div>
        ) : null}
        <div className="ui-entity-badge" aria-hidden="true">
          {badge}
        </div>
        <div className="ui-entity-main">
          {title != null ? <strong className="ui-entity-title">{title}</strong> : null}
          {subtitle != null ? <span className="ui-entity-subline">{subtitle}</span> : null}
          {children}
        </div>
        {actions ? <div className="ui-entity-actions">{actions}</div> : null}
      </div>
      {expanded && expandedContent ? (
        <div className="ui-entity-expanded">{expandedContent}</div>
      ) : null}
    </Tag>
  );
}
