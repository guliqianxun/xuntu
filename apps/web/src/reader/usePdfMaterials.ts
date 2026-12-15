import { useEffect, useMemo, useState } from 'react';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import { api } from '../app/api';
import {
  detectPdfHeuristicMaterials,
  extractPdfParsedMaterials,
  mergePdfMaterials,
  type DocumentMaterialItem,
  type PdfParsedMaterialPayload,
} from './document-materials';
import { buildPdfCropUrl } from './figure-editor-state';

export type MaterialsSourceMode = 'merged' | 'parsed' | 'heuristic';

export function usePdfMaterials(
  paperId: string,
  pdf: PDFDocumentProxy | null,
  scanEnabled = false,
  sourceMode: MaterialsSourceMode = 'merged',
  parseVersion?: string | null,
) {
  const [parsedItems, setParsedItems] = useState<DocumentMaterialItem[]>([]);
  const [heuristicItems, setHeuristicItems] = useState<DocumentMaterialItem[]>([]);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setParsedItems([]);
    api<{ items?: PdfParsedMaterialPayload[] }>(
      `/papers/${encodeURIComponent(paperId)}/parse-result?format=materials`,
      { signal: controller.signal },
    )
      .then((res) => {
        if (!active) return;
        setParsedItems(extractPdfParsedMaterials(res.items || []));
      })
      .catch(() => {
        if (active) setParsedItems([]);
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [paperId, parseVersion]);

  useEffect(() => {
    setHeuristicItems([]);
  }, [paperId]);

  // Only run the multi-page PDF.js heuristic caption scan when the user actually opens
  // the 「图表公式」 tab, avoiding unnecessary worker contention during initial PDF load.
  useEffect(() => {
    if (!pdf || !scanEnabled) return;
    let active = true;
    setLoading(true);
    void detectPdfHeuristicMaterials(pdf)
      .then((found) => {
        if (active) setHeuristicItems(found);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [pdf, scanEnabled]);

  const items = useMemo(() => {
    const selected =
      sourceMode === 'parsed'
        ? parsedItems
        : sourceMode === 'heuristic'
          ? heuristicItems
          : mergePdfMaterials(parsedItems, heuristicItems);
    return selected.map((item) => {
      const rect = item.cropRect || item.source.position?.rects?.[0];
      if (!rect) return item;
      const thumbScale = item.kind === 'equation' ? 2 : 1.4;
      const zoomScale = item.kind === 'equation' ? 3.5 : 3;
      return {
        ...item,
        imageSrc: item.imageSrc || buildPdfCropUrl(paperId, item.page, rect, thumbScale),
        highResImageSrc:
          item.highResImageSrc ||
          item.imageSrc ||
          buildPdfCropUrl(paperId, item.page, rect, zoomScale),
      };
    });
  }, [paperId, parsedItems, heuristicItems, sourceMode]);

  return {
    items,
    loading,
    parsedCount: parsedItems.length,
    heuristicCount: heuristicItems.length,
  };
}
