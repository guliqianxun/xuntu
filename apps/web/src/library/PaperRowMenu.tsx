import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';
import { Seal } from '../critique/Seal';
import { saveVerdict, type VerdictGrade } from '../critique/critique';
import type { CustomFieldSchema } from './custom-fields';
import { api } from '../app/api';
import { AttachPaperDialog, PaperCollectionsEditor } from './LibraryDialogs';
import type { LibraryPaper, Organization } from './library-state';
import { PaperFieldsDialog } from './PaperFieldsDialog';
import { syncInboxPopoverPosition } from './popover-position';
import { VerdictGradesDialog } from './VerdictGradesDialog';
import '../ui/popover.css';

export type RowMenuTarget = { paper: LibraryPaper; childCount: number };

/**
 * The one ⋯ menu all rows share (a 600-row list keeps one popover, not 600): which row it is open
 * for, and opening it under that row's button.
 */
export function useRowMenu() {
  const [menuTarget, setMenuTarget] = useState<RowMenuTarget | null>(null);
  const rowPopoverRef = useRef<HTMLDivElement>(null);
  const activeRowTriggerRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    const pop = rowPopoverRef.current;
    if (!pop) return;
    const onToggle = (event: Event) => {
      const toggleEvent = event as ToggleEvent;
      if (toggleEvent.newState === 'closed') {
        activeRowTriggerRef.current?.style.removeProperty('anchor-name');
        activeRowTriggerRef.current = null;
        setMenuTarget(null);
      }
    };
    pop.addEventListener('toggle', onToggle);
    return () => pop.removeEventListener('toggle', onToggle);
  }, []);

  const openRowMenu = useCallback(
    (targetPaper: LibraryPaper, childCount: number, triggerBtn: HTMLButtonElement) => {
      const pop = rowPopoverRef.current;
      if (!pop) return;
      if (menuTarget?.paper.id === targetPaper.id && pop.matches(':popover-open')) {
        pop.hidePopover();
        return;
      }
      activeRowTriggerRef.current?.style.removeProperty('anchor-name');
      triggerBtn.style.setProperty('anchor-name', '--paper-row-active');
      activeRowTriggerRef.current = triggerBtn;
      syncInboxPopoverPosition(pop, triggerBtn, 210, 230);
      setMenuTarget({ paper: targetPaper, childCount });
      pop.showPopover();
    },
    [menuTarget],
  );

  const hideRowMenu = useCallback(() => {
    try {
      rowPopoverRef.current?.hidePopover();
    } catch {
      // Ignore if already closed
    }
  }, []);

  return { menuTarget, rowPopoverRef, openRowMenu, hideRowMenu };
}

/** The ⋯ menu's popover, and the dialogs only it opens. */
export function PaperRowMenu({
  menuTarget,
  rowPopoverRef,
  hideRowMenu,
  copiedBibId,
  copyBibtex,
  organization,
  fieldSchema,
  verdictGrades,
  topLevelPapers,
  setError,
  setDeletingPaper,
  flashNotice,
  onPapersChanged,
  refresh,
  saveOrganization,
  expandItem,
  onSendToCanvas,
}: {
  menuTarget: RowMenuTarget | null;
  rowPopoverRef: RefObject<HTMLDivElement | null>;
  hideRowMenu: () => void;
  copiedBibId: string | null;
  copyBibtex: (paperId: string) => Promise<void>;
  organization: Organization | null;
  fieldSchema: CustomFieldSchema | null;
  verdictGrades: VerdictGrade[];
  topLevelPapers: LibraryPaper[];
  setError: (message: string) => void;
  setDeletingPaper: (target: RowMenuTarget) => void;
  flashNotice: (text: string) => void;
  onPapersChanged: () => void;
  refresh: () => void;
  saveOrganization: (value: Organization) => void;
  expandItem: (paperId: string) => void;
  onSendToCanvas: (paperIds: string[]) => void;
}) {
  const [editingPaper, setEditingPaper] = useState<LibraryPaper | null>(null);
  const [attachingPaper, setAttachingPaper] = useState<LibraryPaper | null>(null);
  const [editingGrades, setEditingGrades] = useState(false);
  const [editingFieldsPaper, setEditingFieldsPaper] = useState<LibraryPaper | null>(null);
  const [extractingMetaId, setExtractingMetaId] = useState<string | null>(null);

  const extractPaperMetadata = useCallback(
    async (paperId: string) => {
      setExtractingMetaId(paperId);
      setError('');
      try {
        await api(`/papers/${encodeURIComponent(paperId)}/metadata/extract`, { method: 'POST' });
        onPapersChanged();
        flashNotice('已更新文献题录信息。');
      } catch (failure) {
        setError((failure as Error).message);
      } finally {
        setExtractingMetaId((prev) => (prev === paperId ? null : prev));
      }
    },
    [flashNotice, onPapersChanged, setError],
  );

  const menuMissingPdf = menuTarget
    ? menuTarget.paper.media_kind !== 'web' && menuTarget.paper.readable === false
    : false;

  return (
    <>
      <div
        id="paper-row-popover"
        ref={rowPopoverRef}
        popover="auto"
        className="anchored-popover paper-row-popover"
        role="menu"
        aria-label="单篇文献操作菜单"
      >
        {menuTarget && (
          <>
            <button
              type="button"
              className="popover-menu-item"
              role="menuitem"
              onClick={() => {
                const pid = menuTarget.paper.id;
                void copyBibtex(pid);
                hideRowMenu();
              }}
            >
              <span>{copiedBibId === menuTarget.paper.id ? '✓ 已复制 BibTeX' : '复制 BibTeX'}</span>
            </button>
            {menuTarget.paper.media_kind !== 'web' && !menuMissingPdf && (
              <button
                type="button"
                className="popover-menu-item"
                role="menuitem"
                disabled={extractingMetaId === menuTarget.paper.id}
                onClick={() => {
                  const pid = menuTarget.paper.id;
                  hideRowMenu();
                  void extractPaperMetadata(pid);
                }}
              >
                <span>
                  {extractingMetaId === menuTarget.paper.id ? '题录识别中…' : '自动补全题录'}
                </span>
              </button>
            )}
            <button
              type="button"
              className="popover-menu-item"
              role="menuitem"
              disabled={!organization}
              onClick={() => {
                const targetPaper = menuTarget.paper;
                hideRowMenu();
                setEditingPaper(targetPaper);
              }}
            >
              <span>整理分类…</span>
            </button>
            <button
              type="button"
              className="popover-menu-item"
              role="menuitem"
              disabled={!fieldSchema}
              onClick={() => {
                const targetPaper = menuTarget.paper;
                hideRowMenu();
                setEditingFieldsPaper(targetPaper);
              }}
            >
              <span>编辑字段…</span>
            </button>
            <button
              type="button"
              className="popover-menu-item"
              role="menuitem"
              onClick={() => {
                const pid = menuTarget.paper.id;
                hideRowMenu();
                onSendToCanvas([pid]);
              }}
            >
              <span>送入专题画布…</span>
            </button>
            {topLevelPapers.length > 1 && (
              <button
                type="button"
                className="popover-menu-item"
                role="menuitem"
                onClick={() => {
                  const targetPaper = menuTarget.paper;
                  hideRowMenu();
                  setAttachingPaper(targetPaper);
                }}
              >
                <span>合并为其他文献的子附件…</span>
              </button>
            )}
            <div className="popover-menu-item critique-menu-seals" role="group" aria-label="判定">
              <span>判定</span>
              {(() => {
                // A grade no longer offered stays on the document it was stamped on.
                const current = menuTarget.paper.critique;
                const stamped = current?.grade;
                const offered =
                  stamped && !verdictGrades.some((grade) => grade.key === stamped.key)
                    ? [...verdictGrades, stamped]
                    : verdictGrades;
                return offered.map((grade) => {
                  const pressed = current?.verdict === grade.key;
                  return (
                    <button
                      key={grade.key}
                      type="button"
                      role="menuitemcheckbox"
                      aria-checked={pressed}
                      className="critique-seal-button"
                      title={pressed ? `撤销「${grade.label}」` : grade.label}
                      onClick={() => {
                        hideRowMenu();
                        saveVerdict(menuTarget.paper.id, {
                          verdict: pressed ? null : grade.key,
                        }).catch((failure: Error) => setError(failure.message));
                      }}
                    >
                      <Seal grade={grade} />
                    </button>
                  );
                });
              })()}
              <button
                type="button"
                role="menuitem"
                className="critique-grades-edit"
                title="自定义判定等级"
                aria-label="自定义判定等级"
                onClick={() => {
                  hideRowMenu();
                  setEditingGrades(true);
                }}
              >
                ✎
              </button>
            </div>
            <hr className="popover-divider" />
            <button
              type="button"
              className="popover-menu-item is-danger"
              role="menuitem"
              onClick={() => {
                const target = menuTarget;
                hideRowMenu();
                setDeletingPaper(target);
              }}
            >
              <span>删除文献…</span>
            </button>
          </>
        )}
      </div>
      {editingPaper && organization && (
        <PaperCollectionsEditor
          paper={editingPaper}
          organization={organization}
          onSaved={saveOrganization}
          onConflict={refresh}
          onClose={() => setEditingPaper(null)}
        />
      )}
      {editingGrades && (
        <VerdictGradesDialog grades={verdictGrades} onClose={() => setEditingGrades(false)} />
      )}
      {editingFieldsPaper && fieldSchema && (
        <PaperFieldsDialog
          paper={editingFieldsPaper}
          schema={fieldSchema}
          onSaved={onPapersChanged}
          onClose={() => setEditingFieldsPaper(null)}
        />
      )}
      {attachingPaper && (
        <AttachPaperDialog
          paper={attachingPaper}
          candidates={topLevelPapers.filter((item) => item.id !== attachingPaper.id)}
          onAttached={(targetParentId) => {
            onPapersChanged();
            refresh();
            expandItem(targetParentId);
          }}
          onClose={() => setAttachingPaper(null)}
        />
      )}
    </>
  );
}
