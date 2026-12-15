import type { ReactNode } from 'react';
import { runViewTransition } from '../app/view-transition';

export type SegmentedTabItem<T extends string = string> = {
  id: T;
  label: ReactNode;
  badge?: ReactNode;
  disabled?: boolean;
  title?: string;
};

export type SegmentedTabsProps<T extends string = string> = {
  items: readonly SegmentedTabItem<T>[];
  value: T;
  onChange: (id: T) => void;
  variant?: 'pills' | 'segmented';
  roleType?: 'tablist' | 'group';
  'aria-label': string;
  idPrefix?: string;
  className?: string;
  withViewTransition?: boolean;
};

export function SegmentedTabs<T extends string = string>({
  items,
  value,
  onChange,
  variant = 'pills',
  roleType = 'tablist',
  'aria-label': ariaLabel,
  idPrefix,
  className,
  withViewTransition = true,
}: SegmentedTabsProps<T>) {
  const containerClass = ['ui-tabs', `ui-tabs--${variant}`, className].filter(Boolean).join(' ');

  return (
    <div className={containerClass} role={roleType} aria-label={ariaLabel}>
      {items.map((item) => {
        const isActive = item.id === value;
        const roleProps =
          roleType === 'tablist'
            ? ({
                role: 'tab',
                id: idPrefix ? `${idPrefix}-tab-${item.id}` : undefined,
                'aria-controls': idPrefix ? `${idPrefix}-panel-${item.id}` : undefined,
                'aria-selected': isActive,
              } as const)
            : ({
                'aria-pressed': isActive,
              } as const);
        return (
          <button
            key={item.id}
            type="button"
            className={`ui-tab-btn${isActive ? ' is-active' : ''}`}
            disabled={item.disabled}
            title={item.title}
            {...roleProps}
            onClick={() => {
              if (item.id === value) return;
              if (withViewTransition) {
                runViewTransition(() => onChange(item.id));
              } else {
                onChange(item.id);
              }
            }}
          >
            <span>{item.label}</span>
            {item.badge}
          </button>
        );
      })}
    </div>
  );
}
