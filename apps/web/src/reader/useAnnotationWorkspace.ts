import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api, ApiError } from '../app/api';
import {
  draftGlossIds,
  mergeAnnotationDraft,
  readAnnotationDraft,
  sameDocument,
  type AnnotationDraft,
  type AnnotationSnapshot,
} from './paper-reader-state';

export type AnnotationWorkspace = ReturnType<typeof useAnnotationWorkspace>;

/**
 * The PDF annotation document of one paper: load, per-tab draft recovery, compare-and-swap
 * save, and conflict merge. `workspaceRef` always holds the latest draft, including edits
 * React has not rendered yet.
 */
export function useAnnotationWorkspace(
  paperId: string,
  sourceSha256: string,
  setMessage: (message: string) => void,
) {
  const [workspace, setWorkspace] = useState<AnnotationDraft | null>(null);
  const workspaceRef = useRef<AnnotationDraft | null>(null);
  const [annotationError, setAnnotationError] = useState('');
  const [storageError, setStorageError] = useState('');
  const [downloadedDraft, setDownloadedDraft] = useState<AnnotationDraft | null>(null);
  const [busy, setBusy] = useState(false);
  const pendingSave = useRef<Promise<void> | null>(null);
  /** Highlights kept from 译 (留): the translation is the machine's, not the reader's words. */
  const glossIds = useRef(new Set<string>());
  const [conflict, setConflict] = useState(false);
  const [latest, setLatest] = useState<AnnotationSnapshot | null>(null);
  const [choices, setChoices] = useState<Record<string, 'local' | 'current'>>({});
  const storageKey = `xuntu:pdf-draft:${paperId}`;
  const endpoint = `/papers/${encodeURIComponent(paperId)}/pdf-annotations`;
  const dirty = !!workspace && !sameDocument(workspace.base.document, workspace.document);
  const comparison =
    workspace && latest
      ? mergeAnnotationDraft(workspace.base.document, workspace.document, latest.document, choices)
      : null;

  function replaceWorkspace(value: AnnotationDraft) {
    workspaceRef.current = value;
    setWorkspace(value);
  }

  useEffect(() => {
    let live = true;
    api<AnnotationSnapshot>(endpoint)
      .then((snapshot) => {
        if (!live) return;
        let recovered: AnnotationDraft | null = null;
        try {
          recovered = readAnnotationDraft(sessionStorage, storageKey, sourceSha256);
        } catch {
          /* The server copy can still be read. */
        }
        replaceWorkspace(recovered || { base: snapshot, document: snapshot.document });
        if (recovered) {
          glossIds.current = new Set(draftGlossIds(recovered));
          setMessage('已恢复此标签页的标注草稿。');
          if (recovered.base.revision !== snapshot.revision) {
            setLatest(snapshot);
            setConflict(true);
            setAnnotationError('服务器标注已更新。请比较并合并草稿后保存。');
          }
        }
      })
      .catch((error) => {
        if (live) setAnnotationError(error.message);
      });
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- setMessage comes from the caller and may change identity every render; reloading the workspace on that would refetch in a loop
  }, [endpoint, sourceSha256, storageKey]);

  useLayoutEffect(() => {
    if (!workspace) return;
    try {
      if (dirty) {
        // The 留 marks go with the draft: lost on a reload, a translation would pass as the
        // reader's own words.
        const draft = { ...workspace, glossIds: [...glossIds.current] };
        sessionStorage.setItem(storageKey, JSON.stringify(draft));
      } else sessionStorage.removeItem(storageKey);
      setStorageError('');
    } catch {
      setStorageError('浏览器无法保留标注草稿，请下载草稿后再关闭。');
    }
  }, [workspace, dirty, storageKey]);

  async function saveAnnotations(): Promise<void> {
    if (pendingSave.current) return pendingSave.current;
    const editing = workspaceRef.current;
    if (!editing) throw new Error('标注尚未载入，请先重新载入标注。');
    if (conflict) throw new Error('请先比较并合并标注冲突，再关联到笔记。');
    if (sameDocument(editing.base.document, editing.document)) return;
    const operation = async () => {
      setBusy(true);
      setAnnotationError('');
      try {
        const marked = [...glossIds.current];
        const saved = await api<AnnotationSnapshot>(endpoint, {
          method: 'PUT',
          body: JSON.stringify({
            revision: editing.base.revision,
            document: editing.document,
            ...(marked.length ? { gloss_ids: marked } : {}),
          }),
        });
        marked.forEach((id) => glossIds.current.delete(id));
        replaceWorkspace({ base: saved, document: saved.document });
        setMessage('标注已保存。笔记引用会固定到保存时的出处。');
      } catch (error) {
        if (error instanceof ApiError && error.status === 409) setConflict(true);
        setAnnotationError((error as Error).message);
        throw error;
      } finally {
        setBusy(false);
        pendingSave.current = null;
      }
    };
    pendingSave.current = operation();
    return pendingSave.current;
  }

  function downloadDraft() {
    if (!workspace) return;
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(workspace, null, 2)], { type: 'application/json' }),
    );
    const link = document.createElement('a');
    link.href = url;
    link.download = `${paperId}-pdf-draft.json`;
    link.click();
    URL.revokeObjectURL(url);
    setDownloadedDraft(structuredClone(workspace));
  }

  async function readLatest() {
    setBusy(true);
    try {
      const snapshot = await api<AnnotationSnapshot>(endpoint);
      if (!workspace || !dirty) {
        replaceWorkspace({ base: snapshot, document: snapshot.document });
        setConflict(false);
        setAnnotationError('');
        setLatest(null);
      } else {
        setLatest(snapshot);
        setConflict(true);
        setChoices({});
      }
    } catch (error) {
      setAnnotationError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function confirmMerge() {
    if (!comparison || !latest) return;
    replaceWorkspace({ base: latest, document: comparison.document });
    setConflict(false);
    setLatest(null);
    setChoices({});
    setAnnotationError('');
    setMessage('已合并到最新版本，请检查后保存标注。');
  }

  return {
    workspace,
    workspaceRef,
    replaceWorkspace,
    busy,
    pendingSave,
    conflict,
    latest,
    choices,
    setChoices,
    comparison,
    dirty,
    annotationError,
    setAnnotationError,
    storageError,
    downloadedDraft,
    saveAnnotations,
    glossIds,
    readLatest,
    downloadDraft,
    confirmMerge,
  };
}
