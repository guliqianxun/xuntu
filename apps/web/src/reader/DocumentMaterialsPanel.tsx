import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../app/api';
import { copyTextToClipboard } from '../app/clipboard';
import { InlineMathText, MathView } from '../ui/MathView';
import { askSendToCanvas } from '../app/SendToCanvas';
import { FORMULA_OVERRIDES_EVENT } from './ParsedDocumentView';
import { buildPdfCropUrl, sanitizeTargetKey } from './figure-editor-state';
import { validateAndCleanLatex, type LatexValidationResult } from '../ui/latex-validate';
import { useLatexMacros } from '../ui/latex-macros';
import type { CompanionHtmlInfo } from '../library/library-state';
import {
  keptMaterialId,
  materialToKeep,
  suggestNextMaterialLabel,
  type DocumentMaterialItem,
  type MaterialKind,
} from './document-materials';
import type { PdfRect } from './paper-reader-state';
import './document-materials.css';

type FilterKind = 'all' | MaterialKind;

type FormulaOverrideEntry = {
  tex: string;
  source: 'manual' | 'vlm_api';
  updated_at: number | null;
};

export type CustomMaterialPayload = {
  id: string;
  kind: MaterialKind;
  label: string;
  title: string;
  page: number;
  rect?: PdfRect | null;
  block_id?: string | null;
  tex?: string;
  excerpt?: string;
  updated_at?: number;
};

export type MaterialOverrideRecord = {
  label?: string;
  title?: string;
  page?: number;
  rect?: PdfRect | null;
  updated_at?: number;
};

type CropPad = { left: number; right: number; top: number; bottom: number };

const ZERO_PAD: CropPad = { left: 0, right: 0, top: 0, bottom: 0 };

const KIND_LABELS: Record<MaterialKind, string> = {
  figure: '图',
  table: '表',
  equation: '公式',
};

const LATEX_SNIPPETS: { label: string; insert: string }[] = [
  { label: '分式', insert: '\\frac{}{}' },
  { label: '偏导', insert: '\\frac{\\partial }{\\partial t}' },
  { label: '求和', insert: '\\sum_{i=1}^{n} ' },
  { label: '期望', insert: '\\mathbb{E}\\left[ \\right]' },
  { label: '范数', insert: '\\left\\| \\right\\|_2' },
  { label: '粗体', insert: '\\mathbf{}' },
  { label: '梯度', insert: '\\nabla ' },
  { label: '上下标', insert: '_{}^{}' },
];

function applyPadToRect(rect: PdfRect, pad: CropPad): PdfRect {
  return [
    Math.max(0, Math.round((rect[0] - pad.left) * 100) / 100),
    Math.max(0, Math.round((rect[1] - pad.bottom) * 100) / 100),
    Math.round((rect[2] + pad.right) * 100) / 100,
    Math.round((rect[3] + pad.top) * 100) / 100,
  ];
}

function customRecordToMaterialItem(
  rec: CustomMaterialPayload,
  paperId?: string,
): DocumentMaterialItem {
  const rect = Array.isArray(rec.rect) && rec.rect.length === 4 ? (rec.rect as PdfRect) : undefined;
  const page = Math.max(1, Number(rec.page || 1));
  const thumbScale = rec.kind === 'equation' ? 2 : 1.4;
  const zoomScale = rec.kind === 'equation' ? 3.5 : 3;
  const imageSrc = paperId && rect ? buildPdfCropUrl(paperId, page, rect, thumbScale) : undefined;
  const highResImageSrc =
    paperId && rect ? buildPdfCropUrl(paperId, page, rect, zoomScale) : undefined;
  const cleanTitle = (rec.title || rec.tex || rec.label).trim();
  const quote = (rec.excerpt || rec.tex || `${rec.label}: ${cleanTitle}`).slice(0, 400);
  return {
    id: rec.id,
    kind: rec.kind,
    label: rec.label,
    title: cleanTitle,
    locationLabel: rec.block_id || `p.${page}`,
    page,
    blockId: rec.block_id || undefined,
    cropRect: rect,
    cropEstimated: false,
    imageSrc,
    highResImageSrc,
    tex: rec.kind === 'equation' && rec.tex?.trim() ? rec.tex.trim() : undefined,
    excerpt: quote,
    fromCustom: true,
    source: {
      page,
      quote,
      kind: rec.kind,
      origin: 'selection',
      ...(rect
        ? {
            position: {
              pageIndex: page - 1,
              rects: [rect],
            },
          }
        : {}),
      ...(rec.block_id
        ? {
            webAnchor: {
              blockId: rec.block_id,
              start: 0,
              end: quote.length,
            },
          }
        : {}),
    },
  };
}

function IconZoom() {
  return (
    <svg
      viewBox="0 0 16 16"
      width="14"
      height="14"
      aria-hidden="true"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <circle cx="7" cy="7" r="4.5" />
      <path d="M10.4 10.4 14 14M7 5v4M5 7h4" />
    </svg>
  );
}

function IconRebox() {
  return (
    <svg
      viewBox="0 0 16 16"
      width="14"
      height="14"
      aria-hidden="true"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M2.5 5.5V3a.5.5 0 0 1 .5-.5h2.5M10.5 2.5H13a.5.5 0 0 1 .5.5v2.5M13.5 10.5V13a.5.5 0 0 1-.5.5h-2.5M5.5 13.5H3a.5.5 0 0 1-.5-.5v-2.5" />
      <rect x="5" y="5" width="6" height="6" rx="0.8" strokeDasharray="1.8 1.4" />
    </svg>
  );
}

function IconEdit() {
  return (
    <svg
      viewBox="0 0 16 16"
      width="14"
      height="14"
      aria-hidden="true"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M11.3 2.7a1.5 1.5 0 0 1 2.1 2.1L5.8 12.4 2.5 13.5l1.1-3.3 7.7-7.5Z" />
    </svg>
  );
}

function IconMore() {
  return (
    <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="currentColor">
      <circle cx="3.2" cy="8" r="1.25" />
      <circle cx="8" cy="8" r="1.25" />
      <circle cx="12.8" cy="8" r="1.25" />
    </svg>
  );
}

export function DocumentMaterialsPanel({
  paperId,
  items,
  loading = false,
  currentPage,
  activeItemId,
  emptyHint,
  sourceMode = 'merged',
  parsedCount = 0,
  heuristicCount = 0,
  onSourceModeChange,
  capturingKind,
  reboxingItemId,
  incomingCustom,
  incomingPatch,
  onStartPdfCapture,
  onStartPdfRebox,
  onCancelPdfCapture,
  onAiRefine,
  refiningItemId,
  onJump,
  onInspectImage,
  onEditImage,
  onSendToGuide,
  companionHtml,
  canSyncCompanionHtml = false,
  syncingCompanionHtml = false,
  onSyncCompanionHtml,
}: {
  paperId?: string;
  items: DocumentMaterialItem[];
  loading?: boolean;
  currentPage?: number;
  activeItemId?: string | null;
  emptyHint?: string;
  sourceMode?: 'merged' | 'parsed' | 'heuristic';
  parsedCount?: number;
  heuristicCount?: number;
  onSourceModeChange?: (mode: 'merged' | 'parsed' | 'heuristic') => void;
  capturingKind?: MaterialKind | null;
  reboxingItemId?: string | null;
  incomingCustom?: { nonce: string; item: CustomMaterialPayload; openEditor?: boolean } | null;
  incomingPatch?: { nonce: string; itemId: string; patch: MaterialOverrideRecord } | null;
  onStartPdfCapture?: (kind: MaterialKind, suggestedLabel: string) => void;
  onStartPdfRebox?: (item: DocumentMaterialItem) => void;
  onCancelPdfCapture?: () => void;
  onAiRefine?: (item: DocumentMaterialItem) => Promise<void> | void;
  refiningItemId?: string | null;
  onJump: (item: DocumentMaterialItem) => void;
  onInspectImage?: (item: DocumentMaterialItem) => void;
  onEditImage?: (item: DocumentMaterialItem) => void;
  onSendToGuide?: (item: DocumentMaterialItem) => void;
  companionHtml?: CompanionHtmlInfo | null;
  canSyncCompanionHtml?: boolean;
  syncingCompanionHtml?: boolean;
  onSyncCompanionHtml?: () => void;
}) {
  const [filter, setFilter] = useState<FilterKind>('all');
  const [overrides, setOverrides] = useState<Record<string, FormulaOverrideEntry>>({});
  const [materialOverrides, setMaterialOverrides] = useState<
    Record<string, MaterialOverrideRecord>
  >({});
  const [customRecords, setCustomRecords] = useState<CustomMaterialPayload[]>([]);
  const [hiddenIds, setHiddenIds] = useState<string[]>([]);
  const [curationBusyId, setCurationBusyId] = useState<string | null>(null);
  const [curationNotice, setCurationNotice] = useState('');
  const [openMenuId, setOpenMenuId] = useState<string | null>(null);

  // Inline rename/edit meta state for any card
  const [editingMetaId, setEditingMetaId] = useState<string | null>(null);
  const [editMetaLabel, setEditMetaLabel] = useState('');
  const [editMetaTitle, setEditMetaTitle] = useState('');
  const [editMetaBusy, setEditMetaBusy] = useState(false);

  // Quick manual add drawer state
  const [addBarOpen, setAddBarOpen] = useState(false);
  const [addFormOpen, setAddFormOpen] = useState(false);
  const [addKind, setAddKind] = useState<MaterialKind>('equation');
  const [addLabel, setAddLabel] = useState('');
  const [addTitle, setAddTitle] = useState('');
  const [addTex, setAddTex] = useState('');
  const [addBusy, setAddBusy] = useState(false);

  // Equation / full-table zoom & correction modal state
  const [zoomItemId, setZoomItemId] = useState<string | null>(null);
  const [draftTex, setDraftTex] = useState('');
  const [draftSource, setDraftSource] = useState<'manual' | 'vlm_api'>('manual');
  const [cropPad, setCropPad] = useState<CropPad>(ZERO_PAD);
  const [ocrBusy, setOcrBusy] = useState(false);
  const [saveBusy, setSaveBusy] = useState(false);
  const [modalStatus, setModalStatus] = useState('');
  const [modalError, setModalError] = useState('');
  const [copiedTex, setCopiedTex] = useState(false);
  const texInputRef = useRef<HTMLTextAreaElement>(null);

  // Close overflow menu on outside click or Escape key
  useEffect(() => {
    if (!openMenuId) return;
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null;
      if (target?.closest('.material-more-wrap')) return;
      setOpenMenuId(null);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpenMenuId(null);
      }
    };
    window.addEventListener('mousedown', onPointerDown);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('mousedown', onPointerDown);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [openMenuId]);

  // Reset transient per-paper UI state cleanly if paperId changes without remount.
  useEffect(() => {
    setOpenMenuId(null);
    setEditingMetaId(null);
    setAddBarOpen(false);
    setAddFormOpen(false);
    setZoomItemId(null);
    setCurationNotice('');
  }, [paperId]);

  // Load persisted non-destructive formula overrides + manual curation (added / hidden / patched items).
  useEffect(() => {
    if (!paperId) {
      setOverrides({});
      setMaterialOverrides({});
      setCustomRecords([]);
      setHiddenIds([]);
      return;
    }
    let active = true;
    void Promise.all([
      api<{ items?: Record<string, FormulaOverrideEntry> }>(
        `/papers/${encodeURIComponent(paperId)}/formula-overrides`,
      ).catch(() => ({ items: {} })),
      api<{
        added?: CustomMaterialPayload[];
        hidden?: string[];
        overrides?: Record<string, MaterialOverrideRecord>;
      }>(`/papers/${encodeURIComponent(paperId)}/materials-curation`).catch(() => ({
        added: [],
        hidden: [],
        overrides: {},
      })),
    ]).then(([ovRes, curRes]) => {
      if (!active) return;
      setOverrides(ovRes.items || {});
      setCustomRecords(curRes.added || []);
      setHiddenIds(curRes.hidden || []);
      setMaterialOverrides(curRes.overrides || {});
    });
    return () => {
      active = false;
    };
  }, [paperId]);

  useEffect(() => {
    if (!paperId) return;
    const onOverridesChanged = (event: Event) => {
      const detail = (event as CustomEvent<{ paperId?: string }>).detail;
      if (detail?.paperId && detail.paperId !== paperId) return;
      api<{ items?: Record<string, FormulaOverrideEntry> }>(
        `/papers/${encodeURIComponent(paperId)}/formula-overrides`,
      )
        .then((res) => setOverrides(res.items || {}))
        .catch(() => {});
    };
    window.addEventListener(FORMULA_OVERRIDES_EVENT, onOverridesChanged);
    return () => window.removeEventListener(FORMULA_OVERRIDES_EVENT, onOverridesChanged);
  }, [paperId]);

  // Accept newly box-captured custom material from PaperReader immediately.
  useEffect(() => {
    if (!incomingCustom) return;
    const rec = incomingCustom.item;
    setCustomRecords((prev) => [...prev.filter((x) => x.id !== rec.id), rec]);
    setAddBarOpen(false);
    setCurationNotice(`已添加 ${rec.label}（p.${rec.page}）。`);
    if (incomingCustom.openEditor && rec.kind === 'equation') {
      setCopiedTex(false);
      setModalStatus('已框选公式：可直接点「API 截图重识别」或在下方手打 LaTeX。');
      setModalError('');
      setCropPad(ZERO_PAD);
      setDraftTex(rec.tex || '');
      setDraftSource('manual');
      setZoomItemId(rec.id);
    }
  }, [incomingCustom]);

  // Accept re-boxed / patched coordinates from PaperReader immediately.
  useEffect(() => {
    if (!incomingPatch) return;
    const { itemId, patch } = incomingPatch;
    setCustomRecords((prev) =>
      prev.some((x) => x.id === itemId)
        ? prev.map((x) => (x.id === itemId ? { ...x, ...patch } : x))
        : prev,
    );
    setMaterialOverrides((prev) => ({
      ...prev,
      [itemId]: { ...(prev[itemId] || {}), ...patch },
    }));
    setCurationNotice('已更新框选区域并刷新缩略图。');
  }, [incomingPatch]);

  const resolvedItems = useMemo(() => {
    const hiddenSet = new Set(hiddenIds);
    const customMaterialItems = customRecords.map((rec) =>
      customRecordToMaterialItem(rec, paperId),
    );
    const combined = [...items.filter((item) => !hiddenSet.has(item.id)), ...customMaterialItems];

    return combined
      .map((item) => {
        let next = item;
        const patch = materialOverrides[item.id];
        if (patch) {
          const nextPage = patch.page ? Math.max(1, Number(patch.page)) : next.page;
          const nextRect =
            Array.isArray(patch.rect) && patch.rect.length === 4
              ? (patch.rect as PdfRect)
              : next.cropRect;
          const thumbScale = next.kind === 'equation' ? 2 : 1.4;
          const zoomScale = next.kind === 'equation' ? 3.5 : 3;
          const nextLabel = patch.label?.trim() || next.label;
          const nextTitle = patch.title !== undefined ? patch.title : next.title;
          next = {
            ...next,
            label: nextLabel,
            title: nextTitle,
            page: nextPage,
            locationLabel: next.blockId || `p.${nextPage}`,
            cropRect: nextRect,
            cropEstimated: patch.rect ? false : next.cropEstimated,
            imageSrc:
              patch.rect && paperId && nextRect
                ? buildPdfCropUrl(paperId, nextPage, nextRect, thumbScale)
                : next.imageSrc,
            highResImageSrc:
              patch.rect && paperId && nextRect
                ? buildPdfCropUrl(paperId, nextPage, nextRect, zoomScale)
                : next.highResImageSrc,
            source: {
              ...next.source,
              page: nextPage,
              ...(nextRect
                ? {
                    position: {
                      pageIndex: nextPage - 1,
                      rects: [nextRect],
                    },
                  }
                : {}),
            },
          };
        }
        if (next.kind === 'equation') {
          const key = sanitizeTargetKey(`eq:${next.id}`);
          const override = overrides[key];
          if (override?.tex) {
            next = {
              ...next,
              tex: override.tex,
              excerpt: `${next.label}: ${override.tex}`.slice(0, 400),
              source: {
                ...next.source,
                quote: override.tex.slice(0, 400),
              },
            };
          }
        }
        return next;
      })
      .sort((a, b) => a.page - b.page || (a.fraction ?? 0) - (b.fraction ?? 0));
  }, [items, customRecords, hiddenIds, materialOverrides, overrides, paperId]);

  const zoomItem = useMemo(
    () => (zoomItemId ? resolvedItems.find((i) => i.id === zoomItemId) || null : null),
    [resolvedItems, zoomItemId],
  );

  const counts = useMemo(() => {
    const out = { figure: 0, table: 0, equation: 0 };
    for (const item of resolvedItems) {
      out[item.kind] += 1;
    }
    return out;
  }, [resolvedItems]);

  const macros = useLatexMacros();
  const latexChecks = useMemo(() => {
    const map = new Map<string, LatexValidationResult>();
    for (const item of resolvedItems) {
      if (item.kind === 'equation' && item.tex) {
        map.set(item.id, validateAndCleanLatex(item.tex, macros));
      }
    }
    return map;
  }, [resolvedItems, macros]);

  const liveDraftValidation = useMemo(
    () => (draftTex.trim() ? validateAndCleanLatex(draftTex, macros) : null),
    [draftTex, macros],
  );

  const addTexValidation = useMemo(
    () => (addKind === 'equation' && addTex.trim() ? validateAndCleanLatex(addTex, macros) : null),
    [addKind, addTex, macros],
  );

  useEffect(() => {
    if (!zoomItemId) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        setZoomItemId(null);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [zoomItemId]);

  const effectiveFilter: FilterKind = filter !== 'all' && counts[filter] === 0 ? 'all' : filter;

  const visible = useMemo(
    () =>
      effectiveFilter === 'all'
        ? resolvedItems
        : resolvedItems.filter((item) => item.kind === effectiveFilter),
    [resolvedItems, effectiveFilter],
  );

  function openManualAdd(kind: MaterialKind) {
    setAddKind(kind);
    setAddLabel(suggestNextMaterialLabel(kind, resolvedItems));
    setAddTitle('');
    setAddTex('');
    setAddFormOpen(true);
    setCurationNotice('');
  }

  async function submitManualAdd(event: React.FormEvent) {
    event.preventDefault();
    if (!paperId) return;
    const label = addLabel.trim() || suggestNextMaterialLabel(addKind, resolvedItems);
    const title = addTitle.trim();
    const tex = addKind === 'equation' ? addTex.trim() : '';
    if (!title && !tex) return;
    setAddBusy(true);
    try {
      const created = await api<CustomMaterialPayload>(
        `/papers/${encodeURIComponent(paperId)}/materials-curation`,
        {
          method: 'POST',
          body: JSON.stringify({
            kind: addKind,
            label,
            title: title || tex.slice(0, 120),
            page: currentPage || 1,
            tex,
            excerpt: tex || `${label}: ${title}`,
          }),
        },
      );
      setCustomRecords((prev) => [...prev, created]);
      setAddFormOpen(false);
      setAddBarOpen(false);
      setCurationNotice(`已添加 ${created.label}。`);
    } catch (failure) {
      setCurationNotice(`添加失败：${(failure as Error).message}`);
    } finally {
      setAddBusy(false);
    }
  }

  async function submitEditMeta(event: React.FormEvent, item: DocumentMaterialItem) {
    event.preventDefault();
    if (!paperId) return;
    const label = editMetaLabel.trim() || item.label;
    const title = editMetaTitle.trim();
    setEditMetaBusy(true);
    try {
      await api(
        `/papers/${encodeURIComponent(paperId)}/materials-curation/${encodeURIComponent(item.id)}`,
        {
          method: 'PUT',
          body: JSON.stringify({ label, title }),
        },
      );
      setCustomRecords((prev) =>
        prev.some((x) => x.id === item.id)
          ? prev.map((x) => (x.id === item.id ? { ...x, label, title } : x))
          : prev,
      );
      setMaterialOverrides((prev) => ({
        ...prev,
        [item.id]: { ...(prev[item.id] || {}), label, title },
      }));
      setEditingMetaId(null);
      setCurationNotice(`已更新 ${label}。`);
    } catch (failure) {
      setCurationNotice(`保存失败：${(failure as Error).message}`);
    } finally {
      setEditMetaBusy(false);
    }
  }

  async function removeMaterial(item: DocumentMaterialItem) {
    if (!paperId) return;
    setOpenMenuId(null);
    setCurationBusyId(item.id);
    try {
      await api(
        `/papers/${encodeURIComponent(paperId)}/materials-curation/${encodeURIComponent(item.id)}`,
        { method: 'DELETE' },
      );
      if (item.fromCustom) {
        setCustomRecords((prev) => prev.filter((x) => x.id !== item.id));
        setCurationNotice(`已删除 ${item.label}。`);
      } else {
        setHiddenIds((prev) => (prev.includes(item.id) ? prev : [...prev, item.id]));
        setCurationNotice(`已移除 ${item.label}（底部可恢复）。`);
      }
      if (zoomItemId === item.id) setZoomItemId(null);
    } catch (failure) {
      setCurationNotice(`移除失败：${(failure as Error).message}`);
    } finally {
      setCurationBusyId(null);
    }
  }

  async function restoreAllHidden() {
    if (!paperId || hiddenIds.length === 0) return;
    try {
      await api(`/papers/${encodeURIComponent(paperId)}/materials-curation/restore`, {
        method: 'POST',
        body: JSON.stringify({}),
      });
      setHiddenIds([]);
      setCurationNotice('已恢复全部隐藏条目。');
    } catch (failure) {
      setCurationNotice(`恢复失败：${(failure as Error).message}`);
    }
  }

  function openZoom(item: DocumentMaterialItem) {
    setOpenMenuId(null);
    setCopiedTex(false);
    setModalStatus('');
    setModalError('');
    setCropPad(ZERO_PAD);
    const hasRichTable =
      item.kind === 'table' &&
      Boolean(
        item.tableFull && (item.tableFull.headers.length > 0 || item.tableFull.rows.length > 0),
      );
    if (
      item.kind !== 'equation' &&
      !hasRichTable &&
      (item.highResImageSrc || item.imageSrc) &&
      onInspectImage
    ) {
      onInspectImage(item);
      return;
    }
    const key = sanitizeTargetKey(`eq:${item.id}`);
    const saved = overrides[key];
    setDraftTex(saved?.tex ?? item.tex ?? '');
    setDraftSource(saved?.source ?? 'manual');
    setZoomItemId(item.id);
  }

  async function copyLatex(tex: string) {
    const copied = await copyTextToClipboard(tex);
    if (copied) {
      setCopiedTex(true);
      window.setTimeout(() => setCopiedTex(false), 1800);
    }
  }

  function insertSnippet(snippet: string) {
    const el = texInputRef.current;
    setDraftSource('manual');
    if (!el) {
      setDraftTex((prev) => `${prev}${snippet}`);
      return;
    }
    const start = el.selectionStart ?? draftTex.length;
    const end = el.selectionEnd ?? draftTex.length;
    const next = draftTex.slice(0, start) + snippet + draftTex.slice(end);
    setDraftTex(next);
    requestAnimationFrame(() => {
      el.focus();
      const bracePos = snippet.indexOf('{}');
      const cursor = bracePos >= 0 ? start + bracePos + 1 : start + snippet.length;
      el.setSelectionRange(cursor, cursor);
    });
  }

  async function runApiFormulaOcr(item: DocumentMaterialItem, effectiveRect: PdfRect) {
    if (!paperId) return;
    setOcrBusy(true);
    setModalError('');
    setModalStatus('正在截取高清公式图并调用 VLM API 识别…');
    try {
      const res = await api<{ tex: string; provider: string; model: string }>(
        `/papers/${encodeURIComponent(paperId)}/formula-ocr`,
        {
          method: 'POST',
          body: JSON.stringify({
            page: item.page,
            rect: effectiveRect,
            scale: 3.5,
            hint_text: item.tex || item.title || '',
          }),
        },
      );
      setDraftTex(res.tex);
      setDraftSource('vlm_api');
      setModalStatus(`已由 ${res.provider}:${res.model} 识别完成；核对无误后点击「保存订正」。`);
    } catch (failure) {
      setModalError((failure as Error).message);
      setModalStatus('');
    } finally {
      setOcrBusy(false);
    }
  }

  async function saveFormulaOverride(
    item: DocumentMaterialItem,
    texValue: string,
    source: 'manual' | 'vlm_api',
  ) {
    if (!paperId) return;
    const key = sanitizeTargetKey(`eq:${item.id}`);
    setSaveBusy(true);
    setModalError('');
    setModalStatus('');
    try {
      const res = await api<{
        target: string;
        tex: string;
        source: 'manual' | 'vlm_api';
        updated_at: number | null;
      }>(
        `/papers/${encodeURIComponent(paperId)}/formula-overrides?target=${encodeURIComponent(key)}`,
        {
          method: 'PUT',
          body: JSON.stringify({ tex: texValue.trim(), source }),
        },
      );
      setOverrides((prev) => {
        const next = { ...prev };
        if (!res.tex) {
          delete next[key];
        } else {
          next[key] = { tex: res.tex, source: res.source, updated_at: res.updated_at };
        }
        return next;
      });
      window.dispatchEvent(new CustomEvent(FORMULA_OVERRIDES_EVENT, { detail: { paperId } }));
      if (!res.tex) {
        const original = items.find((orig) => orig.id === item.id);
        setDraftTex(original?.tex ?? '');
        setDraftSource('manual');
        setModalStatus('已恢复为默认提取结果。');
      } else {
        setDraftTex(res.tex);
        setModalStatus('已保存订正公式到本机数据库。');
      }
    } catch (failure) {
      setModalError((failure as Error).message);
    } finally {
      setSaveBusy(false);
    }
  }

  const zoomKey = zoomItem ? sanitizeTargetKey(`eq:${zoomItem.id}`) : '';
  const zoomOverride = zoomKey ? overrides[zoomKey] : undefined;
  const baseCropRect = zoomItem?.cropRect || zoomItem?.source.position?.rects?.[0] || null;
  const effectiveCropRect = baseCropRect ? applyPadToRect(baseCropRect, cropPad) : null;
  const liveCropUrl =
    paperId && zoomItem && effectiveCropRect
      ? buildPdfCropUrl(paperId, zoomItem.page, effectiveCropRect, 3.5)
      : zoomItem?.highResImageSrc || zoomItem?.imageSrc || null;

  return (
    <nav className="materials-panel" aria-label="图表与公式目录">
      <div className="materials-top-row">
        <div className="materials-filter-bar" role="group" aria-label="按原材类型筛选">
          <button
            type="button"
            className="materials-filter-chip"
            aria-pressed={effectiveFilter === 'all'}
            onClick={() => setFilter('all')}
          >
            全部 <span>{resolvedItems.length}</span>
          </button>
          {(['figure', 'table', 'equation'] as const).map((kind) => (
            <button
              key={kind}
              type="button"
              className={`materials-filter-chip is-${kind}`}
              aria-pressed={effectiveFilter === kind}
              disabled={counts[kind] === 0}
              onClick={() => setFilter(kind)}
            >
              {KIND_LABELS[kind]} <span>{counts[kind]}</span>
            </button>
          ))}
        </div>

        <div className="materials-top-actions">
          {parsedCount > 0 && onSourceModeChange && (
            <select
              className="materials-source-select"
              aria-label="图表公式数据来源"
              title="切换图表公式数据来源模式"
              value={sourceMode}
              onChange={(event) =>
                onSourceModeChange(event.target.value as 'merged' | 'parsed' | 'heuristic')
              }
            >
              <option value="merged">合并来源</option>
              <option value="parsed">解析/HTML ({parsedCount})</option>
              <option value="heuristic">仅本地 ({heuristicCount})</option>
            </select>
          )}
          {paperId && (
            <button
              type="button"
              className={`material-add-toggle ${addBarOpen || capturingKind ? 'is-open' : ''}`}
              aria-expanded={addBarOpen}
              title="手动框选或录入图、表、公式"
              onClick={() => {
                if (capturingKind || reboxingItemId) {
                  onCancelPdfCapture?.();
                  setAddBarOpen(false);
                } else if (!onStartPdfCapture) {
                  if (addFormOpen) setAddFormOpen(false);
                  else openManualAdd('equation');
                } else {
                  setAddBarOpen((v) => !v);
                  setAddFormOpen(false);
                }
              }}
            >
              {capturingKind || reboxingItemId ? '取消' : '+ 添加'}
            </button>
          )}
        </div>
      </div>

      {(canSyncCompanionHtml || companionHtml) && (
        <div className="materials-companion-bar">
          {companionHtml?.status === 'ready' ? (
            <span className="materials-companion-status is-ready">
              同目录 HTML 已同步 · 共享 {companionHtml.figure_count ?? 0} 图 /{' '}
              {companionHtml.table_count ?? 0} 表 / {companionHtml.equation_count ?? 0} 式
            </span>
          ) : companionHtml?.status === 'queued' ||
            companionHtml?.status === 'fetching' ||
            syncingCompanionHtml ? (
            <span className="materials-companion-status is-busy">
              正在同目录同步 arXiv HTML 图表公式…
            </span>
          ) : companionHtml?.status === 'unavailable' ? (
            <span
              className="materials-companion-status"
              title={companionHtml.error || 'arXiv 官网暂未提供 HTML'}
            >
              官网暂无 HTML（已启用 PDF 原生图表识别）
            </span>
          ) : (
            <>
              <span className="materials-companion-status">
                {companionHtml?.status === 'failed'
                  ? '伴随 HTML 同步未完成，可重试'
                  : 'arXiv 伴随 HTML 未同步'}
              </span>
              {onSyncCompanionHtml && (
                <button
                  type="button"
                  className="material-companion-sync-btn"
                  disabled={syncingCompanionHtml}
                  onClick={onSyncCompanionHtml}
                >
                  {companionHtml?.status === 'failed' ? '重试同步 HTML' : '同步图表公式'}
                </button>
              )}
            </>
          )}
        </div>
      )}

      {paperId && addBarOpen && onStartPdfCapture && (
        <div className="materials-curation-bar" role="group" aria-label="手动添加原材">
          {(['figure', 'table', 'equation'] as const).map((kind) => {
            const isPicking = capturingKind === kind;
            return (
              <button
                key={kind}
                type="button"
                className={`material-add-btn ${isPicking ? 'is-capturing' : ''}`}
                aria-pressed={isPicking}
                onClick={() => {
                  if (isPicking) {
                    onCancelPdfCapture?.();
                  } else {
                    setAddFormOpen(false);
                    onStartPdfCapture(kind, suggestNextMaterialLabel(kind, resolvedItems));
                  }
                }}
              >
                {isPicking ? `取消${KIND_LABELS[kind]}` : `框选${KIND_LABELS[kind]}`}
              </button>
            );
          })}
          <button
            type="button"
            className={`material-add-btn ${addFormOpen ? 'is-capturing' : ''}`}
            onClick={() => (addFormOpen ? setAddFormOpen(false) : openManualAdd('equation'))}
          >
            手打录入
          </button>
        </div>
      )}

      {(capturingKind || reboxingItemId) && (
        <p className="materials-capture-banner" role="status">
          {reboxingItemId
            ? '请在左侧 PDF 上拖动已有选框四边或四角微调（点框上方「重画新框」可重新拉框，Esc 退出）。'
            : `请在左侧 PDF 上直接拖框截取「${KIND_LABELS[capturingKind!]}」，松手即入目录（Esc 取消）。`}
        </p>
      )}

      {addFormOpen && paperId && (
        <form className="materials-manual-form" onSubmit={(e) => void submitManualAdd(e)}>
          <div className="materials-manual-row">
            <select
              aria-label="原材类型"
              value={addKind}
              onChange={(e) => {
                const nextKind = e.target.value as MaterialKind;
                setAddKind(nextKind);
                setAddLabel(suggestNextMaterialLabel(nextKind, resolvedItems));
              }}
            >
              <option value="equation">公式</option>
              <option value="figure">图</option>
              <option value="table">表</option>
            </select>
            <input
              type="text"
              aria-label="编号标签"
              placeholder="如 式 (11) / 图 8"
              value={addLabel}
              onChange={(e) => setAddLabel(e.target.value)}
            />
          </div>
          {addKind === 'equation' ? (
            <>
              <textarea
                className="material-latex-editor"
                rows={2}
                placeholder="输入 LaTeX 公式（实时预览校验）…"
                value={addTex}
                onChange={(e) => setAddTex(e.target.value)}
              />
              {addTex.trim() && (
                <div className="material-math-preview">
                  {addTexValidation?.status === 'valid' ? (
                    <MathView tex={addTexValidation.cleanTex} displayMode={false} />
                  ) : (
                    <code className="material-latex-source-preview">
                      {addTexValidation?.cleanTex || addTex}
                    </code>
                  )}
                  {addTexValidation && addTexValidation.status !== 'valid' && (
                    <small className="material-math-quiet-note">
                      公式待修订（保存后仍可随时通过截图重识别校准）
                    </small>
                  )}
                </div>
              )}
            </>
          ) : (
            <input
              type="text"
              aria-label="标题或说明"
              placeholder={`输入${KIND_LABELS[addKind]}标题或说明…`}
              value={addTitle}
              onChange={(e) => setAddTitle(e.target.value)}
            />
          )}
          <div className="materials-manual-actions">
            <button
              type="submit"
              className="button small primary"
              disabled={addBusy || (addKind === 'equation' ? !addTex.trim() : !addTitle.trim())}
            >
              {addBusy ? '保存中…' : '加入目录'}
            </button>
            <button type="button" className="button small" onClick={() => setAddFormOpen(false)}>
              取消
            </button>
          </div>
        </form>
      )}

      {curationNotice && (
        <p className="materials-curation-notice" role="status">
          {curationNotice}
        </p>
      )}

      {loading && resolvedItems.length === 0 ? (
        <p className="muted pdf-outline-empty">正在提取文档图表与公式目录…</p>
      ) : resolvedItems.length === 0 ? (
        <div className="materials-empty">
          <p className="muted pdf-outline-empty">
            {emptyHint || '暂未检测到图、表或公式，可点右上角「+ 添加」快速手动录入。'}
          </p>
        </div>
      ) : (
        <ul className="materials-list">
          {visible.map((item) => {
            const isCurrent = currentPage != null && item.page === currentPage;
            const isActive = activeItemId != null && item.id === activeItemId;
            const isReboxing = reboxingItemId === item.id;
            const validation = item.kind === 'equation' ? latexChecks.get(item.id) : undefined;
            const eqOverride =
              item.kind === 'equation' ? overrides[sanitizeTargetKey(`eq:${item.id}`)] : undefined;
            const boxPatched = Boolean(materialOverrides[item.id]?.rect);
            const hasImage = Boolean(item.imageSrc || item.highResImageSrc);
            const showThumbInCard =
              Boolean(item.imageSrc) &&
              (item.kind === 'figure' ||
                (item.kind === 'table' && !item.tablePreview) ||
                (item.kind === 'equation' && (!item.tex || validation?.status !== 'valid')));
            const canZoom =
              hasImage ||
              item.kind === 'equation' ||
              Boolean(item.tableFull && item.tableFull.rows.length > 0);
            const isEditingThisMeta = editingMetaId === item.id;

            return (
              <li
                key={item.id}
                className={`material-card is-${item.kind} ${isCurrent ? 'is-current' : ''} ${isActive ? 'is-active' : ''} ${isReboxing ? 'is-reboxing' : ''}`}
              >
                <div className="material-card-top">
                  <button
                    type="button"
                    className="material-card-head-jump"
                    onClick={() => onJump(item)}
                    title={`点击定位到 ${item.label}（${item.locationLabel}）`}
                  >
                    <span className={`material-kind-badge is-${item.kind}`}>{item.label}</span>
                    <span className="material-location">{item.locationLabel}</span>
                    {item.sharedFromHtml && (
                      <span
                        className="material-shared-pill"
                        title="结构化内容共享自同目录 arXiv HTML 快照"
                      >
                        HTML
                      </span>
                    )}
                    {(eqOverride || boxPatched || item.fromCustom) && (
                      <span className="material-status-dot is-ok" title="已手动订正或添加" />
                    )}
                    {validation && validation.status !== 'valid' && (
                      <span
                        className="material-subtle-tag"
                        title="存在未识别宏或疑似截断，点击右侧放大图标可修订"
                      >
                        公式待修订
                      </span>
                    )}
                  </button>

                  <div className="material-icon-actions">
                    {canZoom && (
                      <button
                        type="button"
                        className="material-icon-btn"
                        aria-label={item.kind === 'equation' ? '放大或订正公式' : '放大查看'}
                        title={item.kind === 'equation' ? '放大 / API 识别或手打订正' : '单独放大'}
                        onClick={() => openZoom(item)}
                      >
                        <IconZoom />
                      </button>
                    )}
                    {onStartPdfRebox && paperId && (
                      <button
                        type="button"
                        className={`material-icon-btn ${isReboxing ? 'is-active' : ''}`}
                        aria-label="在 PDF 上调整框选"
                        title="在 PDF 上拖动边角调整已有选框（支持 AI 自动校准）"
                        onClick={() => {
                          setOpenMenuId(null);
                          if (isReboxing) onCancelPdfCapture?.();
                          else onStartPdfRebox(item);
                        }}
                      >
                        <IconRebox />
                      </button>
                    )}
                    {onEditImage && hasImage && item.kind !== 'equation' && (
                      <button
                        type="button"
                        className="material-icon-btn"
                        aria-label="编辑图片标注"
                        title="裁剪、旋转与矢量标注"
                        onClick={() => onEditImage(item)}
                      >
                        <IconEdit />
                      </button>
                    )}
                    <div className="material-more-wrap">
                      <button
                        type="button"
                        className={`material-icon-btn ${openMenuId === item.id ? 'is-active' : ''}`}
                        aria-label="更多操作"
                        aria-expanded={openMenuId === item.id}
                        title="更多操作（改标题、关联到框架、移除）"
                        onClick={() => setOpenMenuId((cur) => (cur === item.id ? null : item.id))}
                      >
                        <IconMore />
                      </button>
                      {openMenuId === item.id && (
                        <div className="material-more-menu" role="menu">
                          <button
                            type="button"
                            role="menuitem"
                            onClick={() => {
                              setOpenMenuId(null);
                              onJump(item);
                            }}
                          >
                            定位原文
                          </button>
                          {paperId && (
                            <button
                              type="button"
                              role="menuitem"
                              onClick={() => {
                                setOpenMenuId(null);
                                setEditingMetaId(item.id);
                                setEditMetaLabel(item.label);
                                setEditMetaTitle(item.title);
                              }}
                            >
                              修改编号 / 标题
                            </button>
                          )}
                          {onStartPdfRebox && paperId && (
                            <button
                              type="button"
                              role="menuitem"
                              onClick={() => {
                                setOpenMenuId(null);
                                onStartPdfRebox(item);
                              }}
                            >
                              在 PDF 上调整框选
                            </button>
                          )}
                          {onAiRefine && paperId && (
                            <button
                              type="button"
                              role="menuitem"
                              disabled={refiningItemId === item.id}
                              onClick={() => {
                                setOpenMenuId(null);
                                void onAiRefine(item);
                              }}
                            >
                              {refiningItemId === item.id ? 'AI 校准中…' : '✨ AI 自动校准框选'}
                            </button>
                          )}
                          {paperId &&
                            item.kind === 'figure' &&
                            (item.cropRect || item.source.position?.rects?.[0]) && (
                              <>
                                <a
                                  role="menuitem"
                                  href={buildPdfCropUrl(
                                    paperId,
                                    item.page,
                                    (item.cropRect || item.source.position?.rects?.[0])!,
                                    3,
                                    { format: 'svg', download: true },
                                  )}
                                  onClick={() => setOpenMenuId(null)}
                                >
                                  导出矢量 SVG
                                </a>
                                <a
                                  role="menuitem"
                                  href={buildPdfCropUrl(
                                    paperId,
                                    item.page,
                                    (item.cropRect || item.source.position?.rects?.[0])!,
                                    3,
                                    { format: 'pdf', download: true },
                                  )}
                                  onClick={() => setOpenMenuId(null)}
                                >
                                  导出无损矢量 PDF
                                </a>
                              </>
                            )}
                          {onSendToGuide && (
                            <button
                              type="button"
                              role="menuitem"
                              onClick={() => {
                                setOpenMenuId(null);
                                onSendToGuide(item);
                              }}
                            >
                              关联到框架
                            </button>
                          )}
                          {paperId && (
                            <button
                              type="button"
                              role="menuitem"
                              title={
                                item.fromCustom
                                  ? undefined
                                  : '先把这一条存成你自己的条目，再送入专题画布；自动识别的这条仍留在列表里'
                              }
                              onClick={(event) => {
                                setOpenMenuId(null);
                                askSendToCanvas(event.currentTarget, async () => {
                                  const objectId = await keptMaterialId(paperId, item);
                                  if (!item.fromCustom)
                                    setCustomRecords((prev) =>
                                      prev.some((kept) => kept.id === objectId)
                                        ? prev
                                        : [...prev, { id: objectId, ...materialToKeep(item) }],
                                    );
                                  return { kind: 'material', paperId, objectId };
                                });
                              }}
                            >
                              送入专题画布…
                            </button>
                          )}
                          {paperId && (
                            <button
                              type="button"
                              role="menuitem"
                              className="is-danger"
                              disabled={curationBusyId === item.id}
                              onClick={() => void removeMaterial(item)}
                            >
                              {item.fromCustom ? '删除条目' : '移除条目'}
                            </button>
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                </div>

                {isEditingThisMeta ? (
                  <form
                    className="material-inline-meta-form"
                    onSubmit={(e) => void submitEditMeta(e, item)}
                  >
                    <input
                      type="text"
                      aria-label="编号"
                      value={editMetaLabel}
                      onChange={(e) => setEditMetaLabel(e.target.value)}
                    />
                    <input
                      type="text"
                      aria-label="说明标题"
                      value={editMetaTitle}
                      onChange={(e) => setEditMetaTitle(e.target.value)}
                    />
                    <div className="materials-manual-actions">
                      <button
                        type="submit"
                        className="button small primary"
                        disabled={editMetaBusy}
                      >
                        保存
                      </button>
                      <button
                        type="button"
                        className="button small"
                        onClick={() => setEditingMetaId(null)}
                      >
                        取消
                      </button>
                    </div>
                  </form>
                ) : (
                  <>
                    <button
                      type="button"
                      className="material-card-body-jump"
                      onClick={() => onJump(item)}
                    >
                      {item.kind === 'equation' && item.tex && validation?.status === 'valid' ? (
                        <div className="material-math-preview">
                          <MathView tex={validation.cleanTex} displayMode={false} />
                        </div>
                      ) : item.kind === 'equation' && item.tex && validation ? (
                        <div className="material-math-preview is-source-fallback">
                          <code className="material-latex-source-preview">
                            {validation.cleanTex || item.tex}
                          </code>
                        </div>
                      ) : item.kind !== 'equation' || !item.imageSrc ? (
                        <p className="material-card-title">{item.title}</p>
                      ) : null}

                      {item.tablePreview &&
                        (item.tablePreview.headers.length > 0 ||
                          item.tablePreview.rows.length > 0) && (
                          <div className="material-table-preview">
                            <table>
                              {item.tablePreview.headers.length > 0 && (
                                <thead>
                                  <tr>
                                    {item.tablePreview.headers.slice(0, 4).map((cell, idx) => (
                                      <th key={idx}>
                                        <InlineMathText text={cell} bareLatex />
                                      </th>
                                    ))}
                                  </tr>
                                </thead>
                              )}
                              <tbody>
                                {item.tablePreview.rows.map((row, rIdx) => (
                                  <tr key={rIdx}>
                                    {row.slice(0, 4).map((cell, cIdx) => (
                                      <td key={cIdx}>
                                        <InlineMathText text={cell} bareLatex />
                                      </td>
                                    ))}
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                            {item.tablePreview.totalRows > item.tablePreview.rows.length && (
                              <small className="material-table-more">
                                共 {item.tablePreview.totalRows} 行
                              </small>
                            )}
                          </div>
                        )}
                    </button>
                    {item.kind === 'equation' &&
                      validation &&
                      validation.status !== 'valid' &&
                      validation.reason && (
                        <details className="material-math-details">
                          <summary>修订提示</summary>
                          <p>{validation.reason}</p>
                        </details>
                      )}
                  </>
                )}

                {showThumbInCard && item.imageSrc && (
                  <button
                    type="button"
                    className={`material-thumb-button ${item.kind === 'equation' ? 'is-equation-crop' : ''}`}
                    onClick={() => openZoom(item)}
                    title={
                      item.kind === 'equation'
                        ? '点击放大 / API 识别或手打订正'
                        : '点击单独放大查看（右上角 ⛶ 可重新框选）'
                    }
                  >
                    <img src={item.imageSrc} alt={item.title || item.label} loading="lazy" />
                    <span className="material-thumb-zoom-pill">
                      {item.kind === 'equation' ? '放大 / 订正' : '放大'}
                    </span>
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}

      {paperId && hiddenIds.length > 0 && (
        <div className="materials-hidden-footer">
          <span>已移除 {hiddenIds.length} 项</span>
          <button
            type="button"
            className="material-restore-link"
            onClick={() => void restoreAllHidden()}
          >
            恢复全部
          </button>
        </div>
      )}

      {zoomItem && (
        <div
          className="material-zoom-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label={`放大与订正：${zoomItem.label}`}
          onClick={(event) => {
            if (event.target === event.currentTarget) setZoomItemId(null);
          }}
        >
          <div className="material-zoom-modal">
            <header className="material-zoom-header">
              <div className="material-zoom-title">
                <span className={`material-kind-badge is-${zoomItem.kind}`}>{zoomItem.label}</span>
                <strong>{zoomItem.title || zoomItem.label}</strong>
                <span className="material-location">{zoomItem.locationLabel}</span>
              </div>
              <div className="material-zoom-actions">
                {zoomItem.kind === 'equation' && (draftTex.trim() || zoomItem.tex) && (
                  <button
                    type="button"
                    className="button small"
                    onClick={() =>
                      void copyLatex(
                        liveDraftValidation?.cleanTex || draftTex || zoomItem.tex || '',
                      )
                    }
                  >
                    {copiedTex ? '已复制 LaTeX' : '复制 LaTeX'}
                  </button>
                )}
                {onStartPdfRebox && paperId && (
                  <button
                    type="button"
                    className="button small"
                    onClick={() => {
                      const target = zoomItem;
                      setZoomItemId(null);
                      onStartPdfRebox(target);
                    }}
                  >
                    在 PDF 上调整框选
                  </button>
                )}
                {onAiRefine && paperId && (
                  <button
                    type="button"
                    className="button small"
                    disabled={refiningItemId === zoomItem.id}
                    onClick={() => void onAiRefine(zoomItem)}
                  >
                    {refiningItemId === zoomItem.id ? 'AI 校准中…' : '✨ AI 校准框选'}
                  </button>
                )}
                <button
                  type="button"
                  className="button small"
                  onClick={() => {
                    onJump(zoomItem);
                    setZoomItemId(null);
                  }}
                >
                  定位原文
                </button>
                <button
                  type="button"
                  className="material-zoom-close"
                  aria-label="关闭放大视图"
                  onClick={() => setZoomItemId(null)}
                >
                  ×
                </button>
              </div>
            </header>

            <div className="material-zoom-body">
              {zoomItem.kind === 'equation' && (
                <div className="material-zoom-equation">
                  {liveCropUrl && (
                    <section className="material-zoom-section">
                      <div className="material-zoom-section-head">
                        <span>PDF 原稿高清对照</span>
                        <div className="material-crop-controls">
                          {baseCropRect && paperId && (
                            <>
                              <button
                                type="button"
                                className="material-mini-btn"
                                title="向上扩大 14pt 截图范围"
                                onClick={() => setCropPad((p) => ({ ...p, top: p.top + 14 }))}
                              >
                                ↑ 上扩
                              </button>
                              <button
                                type="button"
                                className="material-mini-btn"
                                title="向下扩大 14pt 截图范围"
                                onClick={() => setCropPad((p) => ({ ...p, bottom: p.bottom + 14 }))}
                              >
                                ↓ 下扩
                              </button>
                              <button
                                type="button"
                                className="material-mini-btn"
                                title="左右各扩大 16pt 截图范围"
                                onClick={() =>
                                  setCropPad((p) => ({
                                    ...p,
                                    left: p.left + 16,
                                    right: p.right + 16,
                                  }))
                                }
                              >
                                ↔ 左右扩
                              </button>
                              {(cropPad.top > 0 ||
                                cropPad.bottom > 0 ||
                                cropPad.left > 0 ||
                                cropPad.right > 0) && (
                                <button
                                  type="button"
                                  className="material-mini-btn"
                                  onClick={() => setCropPad(ZERO_PAD)}
                                >
                                  重置框
                                </button>
                              )}
                            </>
                          )}
                          {paperId && effectiveCropRect && (
                            <button
                              type="button"
                              className="button small primary"
                              disabled={ocrBusy || saveBusy}
                              onClick={() => void runApiFormulaOcr(zoomItem, effectiveCropRect)}
                            >
                              {ocrBusy ? 'API 识别中…' : 'API 截图重识别'}
                            </button>
                          )}
                        </div>
                      </div>
                      <div className="material-zoom-crop-stage">
                        <img src={liveCropUrl} alt={zoomItem.label} />
                      </div>
                    </section>
                  )}

                  <section className="material-zoom-section">
                    <div className="material-zoom-section-head">
                      <span>实时 KaTeX 渲染与校验</span>
                      {liveDraftValidation?.status === 'valid' ? (
                        <span className="material-verified-tag">语法与完整性校验通过</span>
                      ) : liveDraftValidation ? (
                        <span className="material-subtle-tag" title={liveDraftValidation.reason}>
                          公式待修订
                        </span>
                      ) : (
                        <span className="material-estimated-tag">
                          点上方「API 截图重识别」或在下方手打 LaTeX
                        </span>
                      )}
                    </div>
                    {draftTex.trim() && (
                      <div className="material-zoom-math-stage">
                        {liveDraftValidation?.status === 'error' ? (
                          <code className="material-latex-source-preview">
                            {liveDraftValidation.cleanTex || draftTex}
                          </code>
                        ) : (
                          <MathView
                            tex={liveDraftValidation?.cleanTex || draftTex}
                            displayMode={true}
                          />
                        )}
                      </div>
                    )}

                    <div className="material-latex-snippets" aria-label="常用 LaTeX 片段">
                      {LATEX_SNIPPETS.map((snip) => (
                        <button
                          key={snip.label}
                          type="button"
                          className="material-mini-btn"
                          title={`插入 ${snip.insert}`}
                          onClick={() => insertSnippet(snip.insert)}
                        >
                          {snip.label}
                        </button>
                      ))}
                    </div>

                    <textarea
                      ref={texInputRef}
                      className="material-latex-editor"
                      rows={3}
                      aria-label="编辑 LaTeX 公式源码"
                      placeholder="在此直接手打或粘贴 LaTeX 公式（无需外层 $$），或点击上方「API 截图重识别」自动生成…"
                      value={draftTex}
                      disabled={ocrBusy || saveBusy}
                      onChange={(event) => {
                        setDraftTex(event.target.value);
                        setDraftSource('manual');
                        setModalError('');
                      }}
                    />

                    {(modalError || modalStatus) && (
                      <p
                        className={`material-formula-feedback ${modalError ? 'is-error' : ''}`}
                        role="status"
                      >
                        {modalError || modalStatus}
                      </p>
                    )}

                    {paperId && (
                      <div className="material-formula-save-bar">
                        <button
                          type="button"
                          className="button small primary"
                          disabled={saveBusy || ocrBusy || !draftTex.trim()}
                          onClick={() => void saveFormulaOverride(zoomItem, draftTex, draftSource)}
                        >
                          {saveBusy ? '保存中…' : '保存订正'}
                        </button>
                        {zoomOverride && (
                          <button
                            type="button"
                            className="button small"
                            disabled={saveBusy || ocrBusy}
                            onClick={() => void saveFormulaOverride(zoomItem, '', 'manual')}
                          >
                            恢复默认
                          </button>
                        )}
                      </div>
                    )}
                  </section>
                </div>
              )}

              {zoomItem.kind === 'table' && zoomItem.tableFull && (
                <>
                  <div className="material-zoom-table-wrap">
                    <table>
                      {zoomItem.tableFull.headers.length > 0 && (
                        <thead>
                          <tr>
                            {zoomItem.tableFull.headers.map((cell, idx) => (
                              <th key={idx}>
                                <InlineMathText text={cell} bareLatex />
                              </th>
                            ))}
                          </tr>
                        </thead>
                      )}
                      <tbody>
                        {zoomItem.tableFull.rows.map((row, rIdx) => (
                          <tr key={rIdx}>
                            {row.map((cell, cIdx) => (
                              <td key={cIdx}>
                                <InlineMathText text={cell} bareLatex />
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {liveCropUrl && (
                    <details className="material-zoom-pdf-compare">
                      <summary>查看 PDF 原稿区域对照</summary>
                      <div className="material-zoom-crop-stage">
                        <img src={liveCropUrl} alt={zoomItem.label} />
                      </div>
                    </details>
                  )}
                </>
              )}
            </div>
          </div>
        </div>
      )}
    </nav>
  );
}
