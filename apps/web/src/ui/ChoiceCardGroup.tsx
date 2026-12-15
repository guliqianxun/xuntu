import { Badge } from './Badge';

export type ChoiceCardOption<T extends string = string> = {
  value: T;
  label: string;
  description?: string;
  recommended?: boolean;
  swatch?: 'system' | 'light' | 'parchment' | 'dark';
  disabled?: boolean;
};

export type ChoiceCardGroupProps<T extends string = string> = {
  ariaLabel: string;
  options: readonly ChoiceCardOption<T>[];
  value: T;
  onChange: (value: T) => void;
  variant?: 'swatch' | 'compact' | 'detailed';
  columns?: 1 | 2 | 3 | 4;
  disabled?: boolean;
  className?: string;
};

export function ChoiceCardGroup<T extends string = string>({
  ariaLabel,
  options,
  value,
  onChange,
  variant = 'compact',
  columns = 2,
  disabled = false,
  className,
}: ChoiceCardGroupProps<T>) {
  const gridClass = ['ui-choice-grid', `ui-choice-grid--cols-${columns}`, className]
    .filter(Boolean)
    .join(' ');

  return (
    <div className={gridClass} role="radiogroup" aria-label={ariaLabel}>
      {options.map((option) => {
        const selected = option.value === value;
        const cardClass = ['ui-choice-card', `ui-choice-card--${variant}`].join(' ');
        return (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={selected}
            disabled={disabled || option.disabled}
            className={cardClass}
            onClick={() => onChange(option.value)}
          >
            {option.swatch ? (
              <span className={`ui-theme-swatch is-${option.swatch}`} aria-hidden="true">
                <span />
                <span />
                <span />
              </span>
            ) : null}
            <span className="ui-choice-card-top">
              <strong>{option.label}</strong>
              {option.recommended ? (
                <Badge tone="accent" size="xs">
                  推荐
                </Badge>
              ) : null}
            </span>
            {option.description ? (
              <span className="ui-choice-card-desc">{option.description}</span>
            ) : null}
          </button>
        );
      })}
    </div>
  );
}
