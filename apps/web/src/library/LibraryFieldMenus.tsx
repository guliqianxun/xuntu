/**
 * Toolbar menus for custom fields (one shared `popover="auto"` node each).
 *
 * LibraryFilterMenu props:
 * - `fields`: schema fields (only `isFilterable` ones are offered), shown by `groups`.
 * - `papers`: top-level papers in the current scope (collection, health check, search) before
 *   the field filters, for `facetValues` counts.
 * - `filters` / `onChange`: the active FieldFilters; the menu returns the whole next object.
 * - `onManage`: footer 「管理字段…」, opens CustomFieldsDialog; absent = disabled (no schema).
 *
 * LibraryGroupMenu props:
 * - `fields`: schema fields; choices come from `groupableDimensions(fields)` (no hidden ones).
 * - `value` / `onChange`: the active GroupDimension, null = ungrouped.
 */
import { useRef, type CSSProperties } from 'react';
import {
  facetValues,
  fieldLabel,
  fieldSections,
  groupableDimensions,
  isFilterable,
  type FieldDefinition,
  type FieldFilters,
  type FieldGroup,
  type GroupDimension,
} from './custom-fields';
import type { LibraryPaper } from './library-state';
import { syncInboxPopoverPosition } from './popover-position';
import '../ui/popover.css';
import './library-field-menus.css';

export type LibraryFilterMenuProps = {
  fields: FieldDefinition[];
  groups: FieldGroup[];
  papers: LibraryPaper[];
  filters: FieldFilters;
  onChange: (filters: FieldFilters) => void;
  onManage?: () => void;
};

export type LibraryGroupMenuProps = {
  fields: FieldDefinition[];
  value: GroupDimension | null;
  onChange: (value: GroupDimension | null) => void;
};

const hide = (popover: HTMLElement | null) => {
  try {
    popover?.hidePopover();
  } catch {
    // Already closed.
  }
};

export function LibraryFilterMenu({
  fields,
  groups,
  papers,
  filters,
  onChange,
  onManage,
}: LibraryFilterMenuProps) {
  const menuRef = useRef<HTMLDivElement | null>(null);
  const filterable = fields.filter(isFilterable);
  const active = filterable.filter((field) => filters[field.key]?.length).length;
  const toggle = (key: string, choice: string) => {
    const current = filters[key] ?? [];
    const chosen = current.includes(choice)
      ? current.filter((item) => item !== choice)
      : [...current, choice];
    const next = { ...filters };
    if (chosen.length) next[key] = chosen;
    else delete next[key];
    onChange(next);
  };
  return (
    <>
      <button
        type="button"
        className={`button small library-field-trigger${active ? ' is-active' : ''}`}
        style={{ anchorName: '--library-filter-trigger' } as CSSProperties}
        popoverTarget="library-filter-popover"
        onClick={(event) =>
          syncInboxPopoverPosition(menuRef.current, event.currentTarget, 260, 380)
        }
      >
        {active ? `筛选 · ${active} ▾` : '筛选 ▾'}
      </button>
      <div
        id="library-filter-popover"
        ref={menuRef}
        popover="auto"
        className="anchored-popover library-filter-popover"
        aria-label="按字段筛选"
      >
        {filterable.length === 0 && <p className="muted">还没有可筛选的字段</p>}
        {fieldSections(filterable, groups).map((section) => (
          <div key={section.group?.key ?? ''} className="library-facet-section">
            {section.group && <h3 className="library-facet-group">{section.group.name}</h3>}
            {section.fields.map((field) => (
              <div
                key={field.key}
                className="library-facet"
                role="group"
                aria-label={fieldLabel(field)}
              >
                <strong>{fieldLabel(field)}</strong>
                {facetValues(field, papers).map((facet) => (
                  <label key={facet.key}>
                    <input
                      type="checkbox"
                      checked={(filters[field.key] ?? []).includes(facet.key)}
                      onChange={() => toggle(field.key, facet.key)}
                    />
                    <span>{facet.label}</span>
                    <small>{facet.count}</small>
                  </label>
                ))}
              </div>
            ))}
          </div>
        ))}
        <hr className="popover-divider" />
        {active > 0 && (
          <button type="button" className="popover-menu-item" onClick={() => onChange({})}>
            清除字段筛选
          </button>
        )}
        <button
          type="button"
          className="popover-menu-item"
          disabled={!onManage}
          onClick={() => {
            hide(menuRef.current);
            onManage?.();
          }}
        >
          管理字段…
        </button>
      </div>
    </>
  );
}

export function LibraryGroupMenu({ fields, value, onChange }: LibraryGroupMenuProps) {
  const menuRef = useRef<HTMLDivElement | null>(null);
  const choices: { id: GroupDimension | null; label: string }[] = [
    { id: null, label: '不分组' },
    ...groupableDimensions(fields),
  ];
  const current = value && choices.find((choice) => choice.id === value);
  return (
    <>
      <button
        type="button"
        className={`button small library-field-trigger${current ? ' is-active' : ''}`}
        style={{ anchorName: '--library-group-trigger' } as CSSProperties}
        popoverTarget="library-group-popover"
        aria-haspopup="menu"
        onClick={(event) =>
          syncInboxPopoverPosition(menuRef.current, event.currentTarget, 200, 320)
        }
      >
        {current ? `分组：${current.label} ▾` : '分组 ▾'}
      </button>
      <div
        id="library-group-popover"
        ref={menuRef}
        popover="auto"
        className="anchored-popover library-group-popover"
        role="menu"
        aria-label="分组方式"
      >
        {choices.map((choice) => (
          <button
            key={choice.id ?? ''}
            type="button"
            role="menuitemradio"
            aria-checked={choice.id === value}
            className="popover-menu-item"
            onClick={() => {
              hide(menuRef.current);
              onChange(choice.id);
            }}
          >
            <span>{choice.label}</span>
          </button>
        ))}
      </div>
    </>
  );
}
