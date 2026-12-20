import type { Dispatch, SetStateAction } from 'react';
import { BrandLoadingBlock } from '../app/BrandMarks';
import { CollectionNavigation } from './CollectionNavigation';
import type { Collection, Organization } from './library-state';

/** The collection list (folded behind a toggle on phones): built-in views, mine, then Zotero's. */
export function LibrarySidebar({
  organization,
  error,
  activeSelection,
  current,
  filteredCount,
  topLevelCount,
  recentReadCount,
  unfiledCount,
  flaggedCount,
  setSelected,
  onNewCollection,
  draggingPaperIds,
  localCollections,
  zoteroCollections,
  counts,
  handleDropPapersToCollection,
  effectiveShowZoteroSidebar,
  zoteroExpanded,
  setZoteroExpanded,
  zoteroPaperCount,
  mobileNavOpen,
  setMobileNavOpen,
}: {
  organization: Organization | null;
  error: string;
  activeSelection: string;
  current: Collection | undefined;
  filteredCount: number;
  topLevelCount: number;
  recentReadCount: number;
  unfiledCount: number;
  flaggedCount: number;
  setSelected: (id: string) => void;
  onNewCollection: () => void;
  draggingPaperIds: string[];
  localCollections: Collection[];
  zoteroCollections: Collection[];
  counts: Map<string, number>;
  handleDropPapersToCollection: (collectionId: string, paperIds: string[]) => void;
  effectiveShowZoteroSidebar: boolean;
  zoteroExpanded: boolean;
  setZoteroExpanded: Dispatch<SetStateAction<boolean>>;
  zoteroPaperCount: number;
  /** Kept by the library, so the drawer stays as it was across a trip to the inbox. */
  mobileNavOpen: boolean;
  setMobileNavOpen: Dispatch<SetStateAction<boolean>>;
}) {
  return (
    <>
      <button
        type="button"
        className="mobile-sidebar-toggle"
        aria-expanded={mobileNavOpen}
        onClick={() => setMobileNavOpen((prev) => !prev)}
      >
        <span className="mobile-sidebar-toggle-lead">
          <span className="mobile-sidebar-toggle-kicker">分类筛选</span>
          <strong>
            {current?.name ||
              (activeSelection === 'recent'
                ? '最近阅读'
                : activeSelection === 'zotero'
                  ? 'Zotero'
                  : activeSelection === 'unfiled'
                    ? '未加入我的分类'
                    : activeSelection === 'flagged'
                      ? '问题文献'
                      : '全部文档')}
          </strong>
          <small>{filteredCount} 篇</small>
        </span>
        <span className="mobile-sidebar-toggle-caret" aria-hidden="true">
          {mobileNavOpen ? '收起 ▴' : '展开 ▾'}
        </span>
      </button>
      <aside
        className={`library-sidebar${mobileNavOpen ? ' is-mobile-open' : ''}`}
        data-card-surface="panel"
        aria-label="文献分类"
      >
        <button
          className="collection-choice"
          aria-current={activeSelection === 'all' ? 'true' : undefined}
          onClick={() => {
            setSelected('all');
            setMobileNavOpen(false);
          }}
        >
          <span>全部文档</span>
          <small>{topLevelCount}</small>
        </button>
        <button
          className="collection-choice"
          aria-current={activeSelection === 'recent' ? 'true' : undefined}
          onClick={() => {
            setSelected('recent');
            setMobileNavOpen(false);
          }}
        >
          <span>最近阅读</span>
          <small>{recentReadCount}</small>
        </button>
        <button
          className="collection-choice"
          disabled={!organization}
          aria-current={activeSelection === 'unfiled' ? 'true' : undefined}
          onClick={() => {
            setSelected('unfiled');
            setMobileNavOpen(false);
          }}
        >
          <span>未加入我的分类</span>
          <small>{unfiledCount}</small>
        </button>
        <button
          className="collection-choice"
          aria-current={activeSelection === 'flagged' ? 'true' : undefined}
          title="判定为「问题」等级，或标出过问题的文献"
          onClick={() => {
            setSelected('flagged');
            setMobileNavOpen(false);
          }}
        >
          <span>问题文献</span>
          <small>{flaggedCount}</small>
        </button>
        <section className={draggingPaperIds.length > 0 ? 'is-drop-zone-active' : undefined}>
          <header>
            <h3>我的分类</h3>
            <button
              className="button small"
              disabled={!organization}
              onClick={onNewCollection}
              aria-label="新建分类"
            >
              ＋ 新建
            </button>
          </header>
          {draggingPaperIds.length > 0 && (
            <p className="collection-drop-hint" role="status">
              松开即可将 {draggingPaperIds.length} 篇文献归入目标分类
            </p>
          )}
          <CollectionNavigation
            collections={localCollections}
            selected={activeSelection}
            onSelect={(id) => {
              setSelected(id);
              setMobileNavOpen(false);
            }}
            counts={counts}
            canDrop={Boolean(organization)}
            dragCount={draggingPaperIds.length}
            onDropPapers={handleDropPapersToCollection}
          />
          {effectiveShowZoteroSidebar && zoteroCollections.length > 0 && (
            <div className="zotero-subcollection-group">
              <div className="zotero-subcollection-row">
                <button
                  type="button"
                  className="collection-disclosure"
                  aria-label={`${zoteroExpanded ? '收起' : '展开'} Zotero 子分类`}
                  aria-expanded={zoteroExpanded}
                  onClick={() => setZoteroExpanded((open) => !open)}
                >
                  {zoteroExpanded ? '▾' : '▸'}
                </button>
                <button
                  type="button"
                  className="collection-choice"
                  aria-current={activeSelection === 'zotero' ? 'true' : undefined}
                  title="Zotero 来源分类（已归入我的分类子级）"
                  onClick={() => {
                    setSelected('zotero');
                    setZoteroExpanded(true);
                    setMobileNavOpen(false);
                  }}
                >
                  <span>Zotero</span>
                  <span className="source-badge">来源</span>
                  <small>{zoteroPaperCount}</small>
                </button>
              </div>
              {zoteroExpanded && (
                <div className="zotero-subcollection-tree">
                  <CollectionNavigation
                    collections={zoteroCollections}
                    selected={activeSelection}
                    onSelect={(id) => {
                      setSelected(id);
                      setMobileNavOpen(false);
                    }}
                    counts={counts}
                  />
                </div>
              )}
            </div>
          )}
          {organization &&
            localCollections.length === 0 &&
            (!effectiveShowZoteroSidebar || zoteroCollections.length === 0) && (
              <p className="muted">暂无个人分类</p>
            )}
        </section>
        {!organization && !error && <BrandLoadingBlock label="正在读取分类…" />}
      </aside>
    </>
  );
}
