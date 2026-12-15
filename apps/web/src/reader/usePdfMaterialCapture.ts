import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import { api } from '../app/api';
import { isSynthesisTab, type ReadingSource, type ReadingTab } from '../guide/reading-guide';
import type { NoteGraphAnchor } from '../knowledge/note-graph.js';
import type { CustomMaterialPayload, MaterialOverrideRecord } from './DocumentMaterialsPanel';
import type { DocumentMaterialItem, MaterialKind } from './document-materials';
import type { FigureEditorTarget } from './FigureEditorDialog';
import { buildPdfCropUrl, sanitizeTargetKey } from './figure-editor-state';
import type { PdfRect, SelectionExcerpt } from './paper-reader-state';
import { usePdfMaterials, type MaterialsSourceMode } from './usePdfMaterials';

type MaterialCapture =
  | { mode: 'add'; kind: MaterialKind; suggestedLabel: string }
  | {
      mode: 'rebox';
      itemId: string;
      label: string;
      title?: string;
      kind: MaterialKind;
      page: number;
      rect: PdfRect | null;
      initialRect: PdfRect | null;
      redraw: boolean;
      refining?: boolean;
      saving?: boolean;
    };

type ReaderHost = {
  paperId: string;
  pdf: PDFDocumentProxy | null;
  machineTextVersion?: string | null;
  notesOpen: boolean;
  readingTab: ReadingTab;
  setReadingTab: (tab: ReadingTab) => void;
  setNotesOpen: (open: boolean) => void;
  setSelectedId: (id: string | null) => void;
  setHistorical: (anchor: NoteGraphAnchor | null) => void;
  setExcerpt: (excerpt: SelectionExcerpt[] | null) => void;
  setAreaMode: (on: boolean) => void;
  setMessage: (message: string) => void;
  changePage: (page: number, fraction?: number) => void;
};

/**
 * Figure / table / equation materials of one PDF: the curated catalogue, the focused item,
 * manual box capture, re-boxing with AI refinement and the crop editor target.
 * The reader keeps page navigation and annotation state and passes its setters in.
 */
export function usePdfMaterialCapture({
  paperId,
  pdf,
  machineTextVersion,
  notesOpen,
  readingTab,
  setReadingTab,
  setNotesOpen,
  setSelectedId,
  setHistorical,
  setExcerpt,
  setAreaMode,
  setMessage,
  changePage,
}: ReaderHost) {
  const [figureEditor, setFigureEditor] = useState<{
    target: FigureEditorTarget;
    source: ReadingSource;
    materialItem?: DocumentMaterialItem;
  } | null>(null);
  const [materialFocus, setMaterialFocus] = useState<{
    id: string;
    page: number;
    rects: PdfRect[];
    label: string;
    item?: DocumentMaterialItem;
  } | null>(null);
  const [materialCapture, setMaterialCapture] = useState<MaterialCapture | null>(null);
  const [refiningMaterialId, setRefiningMaterialId] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const reboxSaveSeqRef = useRef(0);
  const aiRefineAbortRef = useRef<AbortController | null>(null);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      aiRefineAbortRef.current?.abort();
    };
  }, []);
  useEffect(() => {
    aiRefineAbortRef.current?.abort();
    aiRefineAbortRef.current = null;
    reboxSaveSeqRef.current += 1;
    setMaterialFocus(null);
    setMaterialCapture(null);
    setRefiningMaterialId(null);
    setFigureEditor(null);
    setIncomingCanvasMaterial(null);
  }, [paperId]);
  const materialCaptureOriginRef = useRef<'materials' | 'synthesis'>('materials');
  const [incomingCanvasMaterial, setIncomingCanvasMaterial] = useState<{
    id: string;
    item: DocumentMaterialItem;
    openCanvas?: boolean;
  } | null>(null);
  const [curatedAdded, setCuratedAdded] = useState<CustomMaterialPayload[]>([]);
  const [curatedHidden, setCuratedHidden] = useState<string[]>([]);
  const [curatedOverrides, setCuratedOverrides] = useState<Record<string, MaterialOverrideRecord>>(
    {},
  );
  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setCuratedAdded([]);
    setCuratedHidden([]);
    setCuratedOverrides({});
    api<{
      added?: CustomMaterialPayload[];
      hidden?: string[];
      overrides?: Record<string, MaterialOverrideRecord>;
    }>(`/papers/${encodeURIComponent(paperId)}/materials-curation`, {
      signal: controller.signal,
    })
      .then((res) => {
        if (!active) return;
        setCuratedAdded(res.added || []);
        setCuratedHidden(res.hidden || []);
        setCuratedOverrides(res.overrides || {});
      })
      .catch(() => {
        // Curated overrides are optional; leave empty on abort or missing state.
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [paperId]);

  function handleJumpPdfMaterial(item: DocumentMaterialItem) {
    const focusRect = item.cropRect || item.source.position?.rects?.[0];
    const rects = focusRect ? [focusRect] : item.source.position?.rects || [];
    setSelectedId(null);
    setHistorical(null);
    setMaterialFocus(
      rects.length ? { id: item.id, page: item.page, rects, label: item.label, item } : null,
    );
    changePage(item.page, item.fraction ?? 0);
    if (typeof window !== 'undefined' && window.innerWidth <= 900) {
      setNotesOpen(false);
    }
    setMessage(`已定位并高亮 ${item.label}（${item.locationLabel}）。`);
  }
  const prevReboxRefiningRef = useRef(false);
  useEffect(() => {
    const nowReboxRefining = Boolean(materialCapture?.mode === 'rebox' && materialCapture.refining);
    if (prevReboxRefiningRef.current && !materialCapture) {
      aiRefineAbortRef.current?.abort();
      aiRefineAbortRef.current = null;
      setRefiningMaterialId(null);
    }
    prevReboxRefiningRef.current = nowReboxRefining;
  }, [materialCapture]);
  const [incomingCustomMaterial, setIncomingCustomMaterial] = useState<{
    nonce: string;
    item: CustomMaterialPayload;
    openEditor?: boolean;
  } | null>(null);
  const [incomingMaterialPatch, setIncomingMaterialPatch] = useState<{
    nonce: string;
    itemId: string;
    patch: MaterialOverrideRecord;
  } | null>(null);
  const [materialsSourceMode, setMaterialsSourceMode] = useState<MaterialsSourceMode>(() => {
    try {
      const saved = window.localStorage.getItem(`xuntu:materials-source:${paperId}`);
      if (saved === 'parsed' || saved === 'heuristic' || saved === 'merged') return saved;
    } catch {
      /* ignore storage failures */
    }
    return 'merged';
  });
  const handleMaterialsSourceChange = useCallback(
    (next: MaterialsSourceMode) => {
      setMaterialsSourceMode(next);
      try {
        window.localStorage.setItem(`xuntu:materials-source:${paperId}`, next);
      } catch {
        /* ignore storage failures */
      }
    },
    [paperId],
  );
  const {
    items: pdfMaterials,
    loading: pdfMaterialsLoading,
    parsedCount: pdfParsedMaterialCount,
    heuristicCount: pdfHeuristicMaterialCount,
  } = usePdfMaterials(
    paperId,
    pdf,
    notesOpen && (readingTab === 'materials' || isSynthesisTab(readingTab)),
    materialsSourceMode,
    machineTextVersion,
  );
  const mergedPdfMaterials = useMemo<DocumentMaterialItem[]>(() => {
    const hiddenSet = new Set(curatedHidden);
    const customItems: DocumentMaterialItem[] = curatedAdded.map((rec) => {
      const rect =
        Array.isArray(rec.rect) && rec.rect.length === 4 ? (rec.rect as PdfRect) : undefined;
      const pg = Math.max(1, Number(rec.page || 1));
      const thumbScale = rec.kind === 'equation' ? 2 : 1.4;
      const zoomScale = rec.kind === 'equation' ? 3.5 : 3;
      const cleanTitle = (rec.title || rec.tex || rec.label).trim();
      const quote = (rec.excerpt || rec.tex || `${rec.label}: ${cleanTitle}`).slice(0, 400);
      return {
        id: rec.id,
        kind: rec.kind,
        label: rec.label,
        title: cleanTitle,
        locationLabel: rec.block_id || `p.${pg}`,
        page: pg,
        blockId: rec.block_id || undefined,
        cropRect: rect,
        cropEstimated: false,
        imageSrc: rect ? buildPdfCropUrl(paperId, pg, rect, thumbScale) : undefined,
        highResImageSrc: rect ? buildPdfCropUrl(paperId, pg, rect, zoomScale) : undefined,
        tex: rec.kind === 'equation' && rec.tex?.trim() ? rec.tex.trim() : undefined,
        excerpt: quote,
        fromCustom: true,
        source: {
          page: pg,
          quote,
          kind: rec.kind,
          origin: 'selection',
          ...(rect ? { position: { pageIndex: pg - 1, rects: [rect] } } : {}),
        },
      };
    });
    return [...pdfMaterials.filter((m) => !hiddenSet.has(m.id)), ...customItems]
      .map((item) => {
        const patch = curatedOverrides[item.id];
        if (!patch) return item;
        const nextPage = patch.page ? Math.max(1, Number(patch.page)) : item.page;
        const nextRect =
          Array.isArray(patch.rect) && patch.rect.length === 4
            ? (patch.rect as PdfRect)
            : item.cropRect;
        const thumbScale = item.kind === 'equation' ? 2 : 1.4;
        const zoomScale = item.kind === 'equation' ? 3.5 : 3;
        return {
          ...item,
          label: patch.label?.trim() || item.label,
          title: patch.title !== undefined ? patch.title : item.title,
          page: nextPage,
          locationLabel: item.blockId || `p.${nextPage}`,
          cropRect: nextRect,
          imageSrc:
            patch.rect && nextRect
              ? buildPdfCropUrl(paperId, nextPage, nextRect, thumbScale)
              : item.imageSrc,
          highResImageSrc:
            patch.rect && nextRect
              ? buildPdfCropUrl(paperId, nextPage, nextRect, zoomScale)
              : item.highResImageSrc,
          source: {
            ...item.source,
            page: nextPage,
            ...(nextRect ? { position: { pageIndex: nextPage - 1, rects: [nextRect] } } : {}),
          },
        };
      })
      .sort((a, b) => a.page - b.page || (a.fraction ?? 0) - (b.fraction ?? 0));
  }, [paperId, pdfMaterials, curatedAdded, curatedHidden, curatedOverrides]);

  function openPdfRegionEditor(params: {
    targetKey: string;
    page: number;
    rect: PdfRect;
    title: string;
    subtitle: string;
    source: ReadingSource;
    initialMode?: 'inspect' | 'edit';
    scale?: number;
    materialItem?: DocumentMaterialItem;
  }) {
    setFigureEditor({
      target: {
        targetKey: params.targetKey,
        imageUrl: buildPdfCropUrl(paperId, params.page, params.rect, params.scale ?? 3),
        title: params.title,
        subtitle: params.subtitle,
        initialMode: params.initialMode,
      },
      source: params.source,
      materialItem: params.materialItem,
    });
  }

  function startPdfReboxForItem(item: DocumentMaterialItem) {
    setAreaMode(false);
    setExcerpt(null);
    const initialRect = item.cropRect || item.source.position?.rects?.[0] || null;
    setMaterialCapture({
      mode: 'rebox',
      itemId: item.id,
      label: item.label,
      title: item.title,
      kind: item.kind,
      page: item.page,
      rect: initialRect,
      initialRect,
      redraw: !initialRect,
    });
    setMaterialFocus(
      initialRect
        ? { id: item.id, page: item.page, rects: [initialRect], label: item.label, item }
        : null,
    );
    changePage(item.page, item.fraction ?? 0);
    window.getSelection()?.removeAllRanges();
  }

  async function persistMaterialBoxRect(
    itemId: string,
    label: string,
    pageNumber: number,
    rect: PdfRect,
    noticeText?: string,
  ) {
    const seq = ++reboxSaveSeqRef.current;
    setMaterialCapture((cur) =>
      cur?.mode === 'rebox' && cur.itemId === itemId
        ? { ...cur, page: pageNumber, rect, redraw: false, saving: true }
        : cur,
    );
    try {
      await api(
        `/papers/${encodeURIComponent(paperId)}/materials-curation/${encodeURIComponent(itemId)}`,
        {
          method: 'PUT',
          body: JSON.stringify({ page: pageNumber, rect }),
        },
      );
      if (!mountedRef.current || seq !== reboxSaveSeqRef.current) return;
      setSelectedId(null);
      setHistorical(null);
      setMaterialFocus((cur) => ({
        id: itemId,
        page: pageNumber,
        rects: [rect],
        label,
        item: cur?.item ? { ...cur.item, page: pageNumber, cropRect: rect } : cur?.item,
      }));
      setIncomingMaterialPatch({
        nonce: crypto.randomUUID(),
        itemId,
        patch: { page: pageNumber, rect },
      });
      setCuratedOverrides((prev) => ({
        ...prev,
        [itemId]: { ...(prev[itemId] || {}), page: pageNumber, rect },
      }));
      setFigureEditor((cur) =>
        cur && cur.target.targetKey === `mat:${itemId}`
          ? {
              ...cur,
              target: {
                ...cur.target,
                imageUrl: buildPdfCropUrl(
                  paperId,
                  pageNumber,
                  rect,
                  cur.materialItem?.kind === 'equation' ? 3.5 : 3,
                ),
              },
              materialItem: cur.materialItem
                ? { ...cur.materialItem, page: pageNumber, cropRect: rect }
                : undefined,
            }
          : cur,
      );
      setMessage(
        noticeText || `已更新「${label}」（p.${pageNumber}）框选范围，右侧缩略图已实时刷新。`,
      );
    } catch (error) {
      if (!mountedRef.current || seq !== reboxSaveSeqRef.current) return;
      setMessage(`保存框选范围失败：${(error as Error).message}`);
    } finally {
      if (mountedRef.current && seq === reboxSaveSeqRef.current) {
        setMaterialCapture((cur) =>
          cur?.mode === 'rebox' && cur.itemId === itemId ? { ...cur, saving: false } : cur,
        );
      }
    }
  }

  async function runMaterialAiRefine(
    item: Pick<
      DocumentMaterialItem,
      'id' | 'kind' | 'page' | 'label' | 'title' | 'cropRect' | 'source'
    >,
  ): Promise<boolean> {
    const activeRect =
      materialCapture?.mode === 'rebox' && materialCapture.itemId === item.id
        ? materialCapture.rect
        : item.cropRect || item.source.position?.rects?.[0] || null;
    aiRefineAbortRef.current?.abort();
    const controller = new AbortController();
    aiRefineAbortRef.current = controller;
    setRefiningMaterialId(item.id);
    setMaterialCapture((cur) =>
      cur?.mode === 'rebox' && cur.itemId === item.id ? { ...cur, refining: true } : cur,
    );
    try {
      const res = await api<{
        item_id: string;
        page: number;
        rect: PdfRect;
        label: string;
        title: string;
        method: string;
        iterations: number;
        reason: string;
      }>(
        `/papers/${encodeURIComponent(paperId)}/materials-curation/${encodeURIComponent(item.id)}/refine-bbox`,
        {
          method: 'POST',
          signal: controller.signal,
          body: JSON.stringify({
            page: item.page,
            rect: activeRect,
            kind: item.kind,
            label: item.label,
            title: item.title,
            max_rounds: 2,
          }),
        },
      );
      if (!mountedRef.current || aiRefineAbortRef.current !== controller) return false;
      const nextLabel = res.label || item.label;
      const nextTitle = res.title || item.title;
      setSelectedId(null);
      setHistorical(null);
      setMaterialFocus((cur) => ({
        id: item.id,
        page: res.page,
        rects: [res.rect],
        label: nextLabel,
        item: cur?.item
          ? {
              ...cur.item,
              page: res.page,
              cropRect: res.rect,
              label: nextLabel,
              title: nextTitle,
            }
          : cur?.item,
      }));
      setIncomingMaterialPatch({
        nonce: crypto.randomUUID(),
        itemId: item.id,
        patch: { page: res.page, rect: res.rect, label: nextLabel, title: nextTitle },
      });
      setCuratedOverrides((prev) => ({
        ...prev,
        [item.id]: {
          ...(prev[item.id] || {}),
          page: res.page,
          rect: res.rect,
          label: nextLabel,
          title: nextTitle,
        },
      }));
      setMaterialCapture((cur) =>
        cur?.mode === 'rebox' && cur.itemId === item.id
          ? { ...cur, page: res.page, rect: res.rect, label: nextLabel, redraw: false }
          : cur,
      );
      setFigureEditor((cur) =>
        cur && cur.target.targetKey === `mat:${item.id}`
          ? {
              ...cur,
              target: {
                ...cur.target,
                imageUrl: buildPdfCropUrl(
                  paperId,
                  res.page,
                  res.rect,
                  item.kind === 'equation' ? 3.5 : 3,
                ),
                title: `${nextLabel}：${nextTitle}`,
              },
              materialItem: cur.materialItem
                ? {
                    ...cur.materialItem,
                    page: res.page,
                    cropRect: res.rect,
                    label: nextLabel,
                    title: nextTitle,
                  }
                : undefined,
            }
          : cur,
      );
      const methodLabel =
        res.method === 'vlm_verify_loop' ? `VLM 视觉校验（${res.iterations} 轮）` : 'PDF 原生锚点';
      setMessage(`已通过${methodLabel}校准「${nextLabel}」：${res.reason}`);
      return true;
    } catch (error) {
      if ((error as Error)?.name === 'AbortError') return false;
      if (!mountedRef.current || aiRefineAbortRef.current !== controller) return false;
      setMessage(`自动校准失败：${(error as Error).message}`);
      return false;
    } finally {
      if (mountedRef.current && aiRefineAbortRef.current === controller) {
        aiRefineAbortRef.current = null;
        setRefiningMaterialId((cur) => (cur === item.id ? null : cur));
        setMaterialCapture((cur) =>
          cur?.mode === 'rebox' && cur.itemId === item.id ? { ...cur, refining: false } : cur,
        );
      }
    }
  }

  /** Consumes a drawn box while a capture or re-box is pending; false leaves it to the reader. */
  function captureMaterialArea(pageNumber: number, rect: PdfRect): boolean {
    if (!materialCapture) return false;
    const pending = materialCapture;
    if (pending.mode === 'rebox') {
      setMaterialCapture({
        ...pending,
        page: pageNumber,
        rect,
        redraw: false,
      });
      void persistMaterialBoxRect(
        pending.itemId,
        pending.label,
        pageNumber,
        rect,
        `已重新绘制「${pending.label}」（p.${pageNumber}），可继续拖动边角微调或点「完成」。`,
      );
      return true;
    }
    setMaterialCapture(null);
    const kindName =
      pending.kind === 'figure' ? '插图' : pending.kind === 'table' ? '表格' : '公式';
    void api<CustomMaterialPayload>(`/papers/${encodeURIComponent(paperId)}/materials-curation`, {
      method: 'POST',
      body: JSON.stringify({
        kind: pending.kind,
        label: pending.suggestedLabel,
        title: `第 ${pageNumber} 页手动框选${kindName}`,
        page: pageNumber,
        rect,
        excerpt: `${pending.suggestedLabel}（p.${pageNumber} 手动框选）`,
      }),
    })
      .then((created) => {
        setSelectedId(null);
        setHistorical(null);
        setMaterialFocus({
          id: created.id,
          page: pageNumber,
          rects: [rect],
          label: created.label,
        });
        setCuratedAdded((prev) => [...prev.filter((x) => x.id !== created.id), created]);
        setIncomingCustomMaterial({
          nonce: crypto.randomUUID(),
          item: created,
          openEditor:
            materialCaptureOriginRef.current === 'materials' && pending.kind === 'equation',
        });
        setNotesOpen(true);
        if (materialCaptureOriginRef.current === 'synthesis') {
          const thumbScale = created.kind === 'equation' ? 2 : 1.4;
          const zoomScale = created.kind === 'equation' ? 3.5 : 3;
          const cleanTitle = (created.title || created.tex || created.label).trim();
          const quote = (created.excerpt || created.tex || `${created.label}: ${cleanTitle}`).slice(
            0,
            400,
          );
          const synthesizedItem: DocumentMaterialItem = {
            id: created.id,
            kind: created.kind,
            label: created.label,
            title: cleanTitle,
            locationLabel: `p.${pageNumber}`,
            page: pageNumber,
            cropRect: rect,
            cropEstimated: false,
            imageSrc: buildPdfCropUrl(paperId, pageNumber, rect, thumbScale),
            highResImageSrc: buildPdfCropUrl(paperId, pageNumber, rect, zoomScale),
            tex: created.tex?.trim() || undefined,
            excerpt: quote,
            fromCustom: true,
            source: {
              page: pageNumber,
              quote,
              kind: created.kind,
              origin: 'selection',
              position: { pageIndex: pageNumber - 1, rects: [rect] },
            },
          };
          setIncomingCanvasMaterial({
            id: crypto.randomUUID(),
            item: synthesizedItem,
            openCanvas: false,
          });
          if (!isSynthesisTab(readingTab)) {
            setReadingTab('framework');
          }
          setMessage(`已框选截图「${created.label}」（p.${pageNumber}）并自动收入对象流与白板。`);
        } else {
          setReadingTab('materials');
          setMessage(`已框选并加入「图表公式」目录：${created.label}（p.${pageNumber}）。`);
        }
      })
      .catch((error) => {
        setMessage(`框选添加失败：${(error as Error).message}`);
      });
    return true;
  }

  /** Handlers of the on-page box editor for the item being re-boxed on `pageNumber`. */
  function reboxEditorHandlers(
    capture: Extract<MaterialCapture, { mode: 'rebox' }>,
    pageNumber: number,
  ) {
    return {
      onChangeRect: (nextRect: PdfRect) =>
        void persistMaterialBoxRect(capture.itemId, capture.label, pageNumber, nextRect),
      onFinish: () => {
        const doneLabel = capture.label;
        setMaterialCapture(null);
        setMessage(`已完成「${doneLabel}」框选微调。`);
      },
      onAiRefine: () =>
        void runMaterialAiRefine({
          id: capture.itemId,
          kind: capture.kind,
          page: capture.page,
          label: capture.label,
          title: capture.title || '',
          cropRect: capture.rect || undefined,
          source: {
            page: capture.page,
            quote: capture.label,
            kind: capture.kind,
            origin: 'selection',
          },
        }),
      onStartRedraw: () => {
        setMaterialCapture((cur) => (cur?.mode === 'rebox' ? { ...cur, redraw: true } : cur));
        setMessage(`已切换为重画模式：在「${capture.label}」所在页面重新拖拽绘框（Esc 取消）。`);
      },
      onResetRect: capture.initialRect
        ? () =>
            void persistMaterialBoxRect(
              capture.itemId,
              capture.label,
              pageNumber,
              capture.initialRect!,
              `已将「${capture.label}」还原到调整前位置。`,
            )
        : undefined,
      onCancel: () => {
        cancelMaterialCapture();
        setMessage('已取消框选调整。');
      },
    };
  }

  function startMaterialCapture(
    origin: 'materials' | 'synthesis',
    kind: MaterialKind,
    suggestedLabel: string,
  ) {
    materialCaptureOriginRef.current = origin;
    setAreaMode(false);
    setExcerpt(null);
    setMaterialCapture({ mode: 'add', kind, suggestedLabel });
    window.getSelection()?.removeAllRanges();
  }

  function cancelMaterialCapture() {
    aiRefineAbortRef.current?.abort();
    aiRefineAbortRef.current = null;
    setRefiningMaterialId(null);
    setMaterialCapture(null);
  }

  function openMaterialImage(item: DocumentMaterialItem, mode: 'inspect' | 'edit') {
    const rect = item.cropRect || item.source.position?.rects?.[0];
    const directUrl = item.highResImageSrc || item.imageSrc;
    if (!rect) {
      if (!directUrl) return;
      setFigureEditor({
        target: {
          targetKey: sanitizeTargetKey(`mat:${item.id}`),
          imageUrl: directUrl,
          title: `${item.label}：${item.title}`,
          subtitle:
            mode === 'inspect'
              ? '同目录 HTML 归档原图 · 放大预览'
              : '同目录 HTML 归档原图 · 非破坏性矢量标注',
          initialMode: mode,
        },
        source: item.source,
        materialItem: item,
      });
      return;
    }
    openPdfRegionEditor({
      targetKey: `mat:${item.id}`,
      page: item.page,
      rect,
      title: `${item.label}：${item.title}`,
      subtitle:
        mode === 'inspect'
          ? `p.${item.page} 高清放大预览${item.cropEstimated ? ' · 智能裁切可微调' : ''}`
          : `p.${item.page} 高清 3x 裁切 · 非破坏性矢量标注`,
      source: item.source,
      initialMode: mode,
      scale: item.kind === 'equation' ? 3.5 : 3,
      materialItem: item,
    });
  }

  return {
    figureEditor,
    setFigureEditor,
    materialFocus,
    setMaterialFocus,
    materialCapture,
    refiningMaterialId,
    incomingCanvasMaterial,
    incomingCustomMaterial,
    incomingMaterialPatch,
    pdfMaterials,
    pdfMaterialsLoading,
    pdfParsedMaterialCount,
    pdfHeuristicMaterialCount,
    mergedPdfMaterials,
    materialsSourceMode,
    handleMaterialsSourceChange,
    handleJumpPdfMaterial,
    openPdfRegionEditor,
    openMaterialImage,
    startMaterialCapture,
    cancelMaterialCapture,
    startPdfReboxForItem,
    runMaterialAiRefine,
    captureMaterialArea,
    reboxEditorHandlers,
  };
}
