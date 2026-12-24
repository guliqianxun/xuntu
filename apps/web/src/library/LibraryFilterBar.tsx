import type { RefObject } from 'react';
import { Badge } from '../ui';
import type { LibraryHealthFilter } from './AnalyticsCenterDialog';
import {
  HAS_VALUE,
  NONE_GROUP,
  displayValue,
  fieldLabel,
  type CustomFieldSchema,
  type FieldDefinition,
  type FieldsView,
  type GroupDimension,
} from './custom-fields';
import { LibraryFilterMenu, LibraryGroupMenu } from './LibraryFieldMenus';
import type { Collection, LibraryPaper, LibrarySortMode } from './library-state';
import './library-filter-bar.css';

const HEALTH_FILTER_LABELS: Record<LibraryHealthFilter, string> = {
  unfiled: '未加入我的分类',
  missing_pdf: '缺失本地 PDF 原文',
  incomplete_metadata: '待补全题录（缺作者 / 年份 / DOI）',
};

/** How an active field filter's choice reads on its chip. */
const filterChoiceLabel = (field: FieldDefinition, choice: string) =>
  choice === NONE_GROUP
    ? '未设置 / 未匹配'
    : choice === HAS_VALUE
      ? '已填写'
      : displayValue(field, choice);

/** The list's heading and its controls (sort, 筛选 ▾, 分组 ▾, search), then the active filters. */
export function LibraryFilterBar({
  current,
  paths,
  activeSelection,
  filteredCount,
  sortMode,
  setSortBy,
  sortableFields,
  fields,
  fieldSchema,
  scopedPapers,
  fieldsView,
  setFieldsView,
  groupBy,
  setShowFieldManager,
  query,
  setQuery,
  onClearExternalQuery,
  searchInputRef,
  healthFilter,
  onClearHealthFilter,
  activeFieldFilters,
  clearFieldFilter,
}: {
  current: Collection | undefined;
  paths: Map<string, string>;
  activeSelection: string;
  filteredCount: number;
  sortMode: LibrarySortMode;
  setSortBy: (mode: LibrarySortMode) => void;
  sortableFields: FieldDefinition[];
  fields: FieldDefinition[];
  fieldSchema: CustomFieldSchema | null;
  scopedPapers: LibraryPaper[];
  fieldsView: FieldsView;
  setFieldsView: (update: (view: FieldsView) => FieldsView) => void;
  groupBy: GroupDimension | null;
  setShowFieldManager: (show: boolean) => void;
  query: string;
  setQuery: (query: string) => void;
  onClearExternalQuery?: () => void;
  searchInputRef: RefObject<HTMLInputElement | null>;
  healthFilter: LibraryHealthFilter | null;
  onClearHealthFilter?: () => void;
  activeFieldFilters: FieldDefinition[];
  clearFieldFilter: (key: string) => void;
}) {
  return (
    <>
      <div className="library-filter">
        <div className="library-filter-heading">
          <div className="library-filter-title-row">
            <h2>
              {current?.name ||
                (activeSelection === 'recent'
                  ? '最近阅读'
                  : activeSelection === 'zotero'
                    ? 'Zotero'
                    : activeSelection === 'unfiled'
                      ? '未分类'
                      : activeSelection === 'flagged'
                        ? '问题文献'
                        : '全部文档')}
            </h2>
            <Badge tone="neutral">{filteredCount} 篇</Badge>
          </div>
          {current && paths.get(current.id) && paths.get(current.id) !== current.name && (
            <p className="muted">{paths.get(current.id)}</p>
          )}
        </div>
        <div className="library-filter-controls">
          {activeSelection !== 'recent' && (
            <select
              className="library-sort-select"
              aria-label="文档排序方式"
              value={sortMode}
              onChange={(event) => setSortBy(event.target.value as LibrarySortMode)}
            >
              <option value="recent_read">排序：最近阅读优先</option>
              <option value="created_desc">排序：最近导入</option>
              <option value="year_desc">排序：发表年份（新→旧）</option>
              <option value="year_asc">排序：发表年份（旧→新）</option>
              <option value="title_asc">排序：标题 A→Z</option>
              {sortableFields.map((field) => (
                <option key={field.key} value={`field:${field.key}`}>
                  排序：{fieldLabel(field)}
                </option>
              ))}
            </select>
          )}
          <LibraryFilterMenu
            fields={fields}
            groups={fieldSchema?.groups ?? []}
            papers={scopedPapers}
            filters={fieldsView.filters}
            onChange={(filters) => setFieldsView((view) => ({ ...view, filters }))}
            onManage={fieldSchema ? () => setShowFieldManager(true) : undefined}
          />
          <LibraryGroupMenu
            fields={fields}
            value={groupBy}
            onChange={(next) => setFieldsView((view) => ({ ...view, groupBy: next }))}
          />
          <div className="library-search-box">
            <input
              ref={searchInputRef}
              aria-label="搜索已导入文档"
              placeholder="搜索标题、作者、期刊或标签"
              value={query}
              onChange={(event) => {
                setQuery(event.target.value);
                if (!event.target.value) onClearExternalQuery?.();
              }}
              onKeyDown={(event) => {
                if (event.key === 'Escape') {
                  event.stopPropagation();
                  if (query) {
                    setQuery('');
                    onClearExternalQuery?.();
                  } else {
                    searchInputRef.current?.blur();
                  }
                }
              }}
            />
            {query ? (
              <button
                type="button"
                className="library-search-clear"
                aria-label="清空搜索"
                onClick={() => {
                  setQuery('');
                  onClearExternalQuery?.();
                  searchInputRef.current?.focus();
                }}
              >
                ×
              </button>
            ) : (
              <kbd className="library-search-kbd" aria-hidden="true">
                /
              </kbd>
            )}
          </div>
        </div>
      </div>
      {(healthFilter || query || activeFieldFilters.length > 0) && (
        <div className="active-filter-strip">
          {healthFilter && (
            <span className="active-filter-chip">
              <span>体检筛选：{HEALTH_FILTER_LABELS[healthFilter]}</span>
              <button
                type="button"
                aria-label="清除体检筛选"
                onClick={() => onClearHealthFilter?.()}
              >
                ×
              </button>
            </span>
          )}
          {query && (
            <span className="active-filter-chip">
              <span>关键词：{query}</span>
              <button
                type="button"
                aria-label="清除搜索关键词"
                onClick={() => {
                  setQuery('');
                  onClearExternalQuery?.();
                }}
              >
                ×
              </button>
            </span>
          )}
          {activeFieldFilters.map((field) => (
            <span key={field.key} className="active-filter-chip">
              <span>
                {fieldLabel(field)}：
                {fieldsView.filters[field.key]
                  .map((choice) => filterChoiceLabel(field, choice))
                  .join('、')}
              </span>
              <button
                type="button"
                aria-label={`清除「${fieldLabel(field)}」筛选`}
                onClick={() => clearFieldFilter(field.key)}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      )}
    </>
  );
}
