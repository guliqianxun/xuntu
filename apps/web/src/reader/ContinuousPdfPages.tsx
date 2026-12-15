import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode, RefObject } from 'react';
import { Page } from 'react-pdf';
import { needsMachineText, type TextLayerMode } from './automatic-text-layer';
import { PdfAreaSelector } from './PdfAreaSelector';
import { MachineTextLayer } from './MachineTextLayer';
import type { MachineTextLayout, MachineTextPage } from './machine-text-selection';
import type { PDFDocumentProxy, PDFPageProxy } from 'pdfjs-dist';
import type { PdfRect, ViewportTransform } from './paper-reader-state';
import type { SelectablePdfPage } from './pdf-selection';
import type { ReadingPosition } from './reading-progress';
import {
  layoutPdfPages,
  pageAtOffset,
  pdfAnchorOffset,
  pdfScrollAnchor,
  retainPagesForSelection,
  visiblePdfPages,
} from './continuous-pdf-state';

export type PdfPageInteraction = {
  pageNumber: number;
  element: HTMLDivElement;
  viewport: ViewportTransform;
  point?: { x: number; y: number };
  pages: SelectablePdfPage[];
};
export type PdfPageHighlightRendering = {
  element: RefObject<HTMLDivElement | null>;
  ready: boolean;
  canvasReady: boolean;
  kind: 'native' | 'machine';
  width: number;
  height: number;
  error?: string;
  canvasError?: string;
};
export type PdfNavigation = { page: number; request: number; fraction?: number };
type Props = {
  pdf: PDFDocumentProxy;
  width: number;
  active: boolean;
  currentPage: number;
  navigation: PdfNavigation;
  scrollElement: RefObject<HTMLDivElement | null>;
  pageElement: RefObject<HTMLDivElement | null>;
  selectionPageRegistry?: RefObject<Map<number, SelectablePdfPage>>;
  onCurrentPageChange: (page: number) => void;
  onReadingPosition?: (position: ReadingPosition) => void;
  onTextLayerReady: () => void;
  onPageInteraction: (interaction: PdfPageInteraction) => void;
  areaMode: boolean;
  machineLayout?: MachineTextLayout | null;
  textLayerMode?: TextLayerMode;
  machineLoading?: boolean;
  onAreaSelected: (page: number, rect: PdfRect) => void;
  renderHighlights: (
    page: number,
    viewport: ViewportTransform,
    rendering: PdfPageHighlightRendering,
  ) => ReactNode;
};

function RenderedPdfPage({
  pageNumber,
  width,
  onTextLayerReady,
  onPageInteraction,
  areaMode,
  machinePage,
  textLayerMode,
  machineLoading,
  decisions,
  canvas,
  registerSelectionPage,
  onAreaSelected,
  renderHighlights,
  onRenderSettled,
}: {
  pageNumber: number;
  width: number;
  onTextLayerReady: (page: number) => void;
  onPageInteraction: (interaction: Omit<PdfPageInteraction, 'pages'>) => void;
  areaMode: boolean;
  machinePage?: MachineTextPage;
  textLayerMode: TextLayerMode;
  machineLoading: boolean;
  decisions: Map<number, boolean>;
  canvas: boolean;
  registerSelectionPage: (pageNumber: number, page: SelectablePdfPage | null) => void;
  onAreaSelected: Props['onAreaSelected'];
  renderHighlights: Props['renderHighlights'];
  onRenderSettled?: () => void;
}) {
  const element = useRef<HTMLDivElement>(null);
  const [viewport, setViewport] = useState<ViewportTransform | null>(null);
  const [error, setError] = useState('');
  const [textLoaded, setTextLoaded] = useState(false);
  const [textError, setTextError] = useState('');
  // eslint-disable-next-line react-hooks/exhaustive-deps -- a fresh epoch object per canvas, by design
  const canvasEpoch = useMemo(() => ({}), [canvas]);
  const currentCanvasEpoch = useRef(canvasEpoch);
  currentCanvasEpoch.current = canvasEpoch;
  const [loadedCanvasEpoch, setLoadedCanvasEpoch] = useState<object | null>(null);
  const canvasLoaded = loadedCanvasEpoch === canvasEpoch;
  const [detected, setDetected] = useState<boolean | null>(() => decisions.get(pageNumber) ?? null);
  const live = useRef(true);
  useLayoutEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  const useMachine =
    machinePage?.status === 'supported' &&
    (textLayerMode === 'machine' || (textLayerMode === 'auto' && detected === true));
  const deciding =
    machineLoading ||
    (textLayerMode === 'auto' && machinePage?.status === 'supported' && detected === null);

  const canvasReady = useCallback(() => {
    if (!live.current || currentCanvasEpoch.current !== canvasEpoch) return;
    setLoadedCanvasEpoch(canvasEpoch);
    onRenderSettled?.();
    onTextLayerReady(pageNumber);
  }, [onTextLayerReady, pageNumber, canvasEpoch, onRenderSettled]);
  const rendered = useCallback(
    (proxy: PDFPageProxy) => {
      if (!live.current) return;
      const natural = proxy.getViewport({ scale: 1 });
      setViewport(proxy.getViewport({ scale: width / natural.width }));
      if (
        textLayerMode === 'auto' &&
        machinePage?.status === 'supported' &&
        !decisions.has(pageNumber)
      ) {
        void proxy
          .getTextContent()
          .then((content) => {
            if (!live.current) return;
            const decision = needsMachineText(content, machinePage);
            decisions.set(pageNumber, decision);
            setDetected(decision);
          })
          .catch(() => {
            if (live.current) {
              decisions.set(pageNumber, false);
              setDetected(false);
            }
          });
      }
    },
    [width, textLayerMode, machinePage, decisions, pageNumber],
  );
  const textReady = useCallback(() => {
    if (!live.current) return;
    setTextLoaded(true);
    setTextError('');
    onTextLayerReady(pageNumber);
  }, [onTextLayerReady, pageNumber]);
  const textFailed = useCallback(
    (failure: Error) => {
      if (!live.current) return;
      setTextLoaded(false);
      setTextError(failure.message || '原生文字层无法读取');
      onTextLayerReady(pageNumber);
    },
    [onTextLayerReady, pageNumber],
  );
  useLayoutEffect(() => {
    if (element.current && viewport)
      registerSelectionPage(pageNumber, {
        pageNumber,
        element: element.current,
        viewport,
        kind: useMachine ? 'machine' : 'native',
        machinePage: useMachine ? machinePage : undefined,
        ready: !deciding && textLoaded && !error && !textError,
        renderReady: canvas && canvasLoaded && !error,
        renderError: error,
      });
    return () => registerSelectionPage(pageNumber, null);
  }, [
    pageNumber,
    viewport,
    textLoaded,
    deciding,
    machinePage,
    useMachine,
    registerSelectionPage,
    canvas,
    canvasLoaded,
    error,
    textError,
  ]);
  const renderError = useCallback(
    (failure: Error) => {
      if (!live.current || currentCanvasEpoch.current !== canvasEpoch) return;
      setLoadedCanvasEpoch(null);
      setError(failure.message);
      onRenderSettled?.();
      onTextLayerReady(pageNumber);
    },
    [onTextLayerReady, pageNumber, canvasEpoch, onRenderSettled],
  );
  return (
    <div
      className="paper-reader-page"
      lang=""
      ref={element}
      data-pdf-page={pageNumber}
      onPointerUp={(event) => {
        if (event.button !== undefined && event.button !== 0) return;
        if (element.current && viewport)
          onPageInteraction({
            pageNumber,
            element: element.current,
            viewport,
            point: { x: event.clientX, y: event.clientY },
          });
      }}
      onKeyUp={() => {
        if (element.current && viewport)
          onPageInteraction({ pageNumber, element: element.current, viewport });
      }}
    >
      {error ? (
        <p className="error" lang="zh-CN" role="alert">
          第 {pageNumber} 页无法显示：{error}
        </p>
      ) : (
        <Page
          pageNumber={pageNumber}
          width={width}
          devicePixelRatio={
            typeof window !== 'undefined'
              ? Math.min(Math.max(window.devicePixelRatio || 1, 2), 3)
              : 2
          }
          renderTextLayer={!deciding && !useMachine}
          renderMode={canvas ? 'canvas' : 'none'}
          renderAnnotationLayer={canvas}
          onLoadSuccess={rendered}
          onRenderSuccess={canvasReady}
          onLoadError={renderError}
          onRenderTextLayerSuccess={textReady}
          onGetTextError={textFailed}
          onRenderTextLayerError={textFailed}
          onRenderError={renderError}
          loading={
            <p className="continuous-page-placeholder" lang="zh-CN">
              正在渲染第 {pageNumber} 页…
            </p>
          }
        />
      )}
      {!error && !deciding && viewport && useMachine && machinePage && (
        <MachineTextLayer page={machinePage} viewport={viewport} onReady={textReady} />
      )}
      {viewport &&
        renderHighlights(pageNumber, viewport, {
          element,
          ready: canvas && canvasLoaded && textLoaded && !deciding && !error && !textError,
          canvasReady: canvas && canvasLoaded && !error,
          kind: useMachine ? 'machine' : 'native',
          width: viewport.width,
          height: viewport.height,
          error: error || textError,
          canvasError: error,
        })}
      {viewport && areaMode && (
        <PdfAreaSelector pageNumber={pageNumber} viewport={viewport} onSelect={onAreaSelected} />
      )}
    </div>
  );
}

export function ContinuousPdfPages({
  pdf,
  width,
  active,
  currentPage,
  navigation,
  scrollElement,
  pageElement,
  selectionPageRegistry,
  onCurrentPageChange,
  onReadingPosition,
  onTextLayerReady,
  onPageInteraction,
  areaMode,
  machineLayout,
  textLayerMode = 'machine',
  machineLoading = false,
  onAreaSelected,
  renderHighlights,
}: Props) {
  const root = useRef<HTMLDivElement>(null);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- the dependency list resets the decision cache when the document or text layer changes
  const decisions = useMemo(() => new Map<number, boolean>(), [pdf, machineLayout, textLayerMode]);
  const [ratios, setRatios] = useState(() => Array<number>(pdf.numPages).fill(Math.SQRT2));
  const [metadataReady, setMetadataReady] = useState(false);
  const [metadataSettled, setMetadataSettled] = useState(false);
  const [renderedDocument, setRenderedDocument] = useState<PDFDocumentProxy | null>(null);
  const initialRenderSettled = useCallback(() => setRenderedDocument(pdf), [pdf]);
  const measureRegisteredPage = useRef<() => void>(() => {});
  const [range, setRange] = useState<[number, number]>([0, 1]);
  const rangeRef = useRef(range);
  rangeRef.current = range;
  const [retained, setRetained] = useState<[number, number] | null>(null);
  const gesture = useRef<{ dragging: boolean; keyboard: boolean } | null>(null);
  const localSelectionPages = useRef(new Map<number, SelectablePdfPage>());
  const selectionPages = selectionPageRegistry ?? localSelectionPages;
  const registerSelectionPage = useCallback(
    (number: number, value: SelectablePdfPage | null) => {
      if (value) selectionPages.current.set(number, value);
      else selectionPages.current.delete(number);
      if (value) measureRegisteredPage.current();
    },
    [selectionPages],
  );
  const interact = useCallback(
    (interaction: Omit<PdfPageInteraction, 'pages'>) => {
      onPageInteraction({ ...interaction, pages: [...selectionPages.current.values()] });
    },
    [onPageInteraction, selectionPages],
  );
  const interactionRef = useRef(interact);
  interactionRef.current = interact;
  const retain = useCallback((first: number, last = first) => {
    setRetained((previous) => retainPagesForSelection(previous, [first, last], rangeRef.current));
  }, []);
  const nodePage = useCallback((node: Node | null) => {
    const element =
      node?.nodeType === Node.TEXT_NODE ? node.parentElement : (node as Element | null);
    const text = element?.closest?.('.machine-text-layer, .react-pdf__Page__textContent');
    if (!text || !root.current?.contains(text)) return null;
    const number = Number(text.closest<HTMLElement>('[data-pdf-page]')?.dataset.pdfPage);
    return Number.isInteger(number) && number > 0 ? number : null;
  }, []);
  useEffect(() => {
    const changed = () => {
      const selection = window.getSelection();
      if (!selection || selection.isCollapsed) {
        if (!gesture.current?.dragging && !gesture.current?.keyboard) {
          setRetained(null);
          gesture.current = null;
        }
        return;
      }
      const first = nodePage(selection.anchorNode),
        last = nodePage(selection.focusNode);
      if (first !== null && last !== null)
        retain(Math.min(first, last) - 1, Math.max(first, last) - 1);
      else if (!gesture.current?.dragging && !gesture.current?.keyboard) {
        setRetained(null);
        gesture.current = null;
      }
    };
    const complete = (event: PointerEvent | KeyboardEvent) => {
      if (event.type === 'keyup' ? !gesture.current?.keyboard : !gesture.current?.dragging) return;
      gesture.current = { dragging: false, keyboard: false };
      changed();
      const selection = window.getSelection();
      if (!selection || selection.isCollapsed) return;
      const number = nodePage(selection.focusNode) ?? nodePage(selection.anchorNode);
      const page = number === null ? null : selectionPages.current.get(number);
      if (page)
        interactionRef.current({
          ...page,
          ...('clientX' in event ? { point: { x: event.clientX, y: event.clientY } } : {}),
        });
    };
    const startKeyboard = (event: KeyboardEvent) => {
      if (
        !event.shiftKey ||
        ![
          'ArrowLeft',
          'ArrowRight',
          'ArrowUp',
          'ArrowDown',
          'PageUp',
          'PageDown',
          'Home',
          'End',
        ].includes(event.key)
      )
        return;
      const target = event.target as Element | null;
      if (
        target?.closest?.(
          'input, textarea, select, [contenteditable]:not([contenteditable="false"])',
        )
      )
        return;
      const selection = window.getSelection();
      const first = nodePage(selection?.anchorNode || null),
        last = nodePage(selection?.focusNode || null);
      if (first === null || last === null) return;
      gesture.current = { dragging: false, keyboard: true };
      retain(Math.min(first, last) - 1, Math.max(first, last) - 1);
    };
    const cancel = () => {
      gesture.current = null;
      setRetained(null);
      const selection = window.getSelection();
      if (
        selection &&
        (nodePage(selection.anchorNode) !== null || nodePage(selection.focusNode) !== null)
      )
        selection.removeAllRanges();
    };
    document.addEventListener('selectionchange', changed);
    document.addEventListener('pointerup', complete);
    document.addEventListener('keyup', complete);
    document.addEventListener('keydown', startKeyboard);
    document.addEventListener('pointercancel', cancel);
    return () => {
      document.removeEventListener('selectionchange', changed);
      document.removeEventListener('pointerup', complete);
      document.removeEventListener('keyup', complete);
      document.removeEventListener('keydown', startKeyboard);
      document.removeEventListener('pointercancel', cancel);
    };
  }, [nodePage, retain, selectionPages]);
  useEffect(() => {
    gesture.current = null;
    setRetained(null);
  }, [pdf, width, active, machineLayout]);
  const pages = useMemo(() => layoutPdfPages(ratios, width), [ratios, width]);
  const previousLayout = useRef(pages);
  const readingAnchor = useRef({ index: 0, fraction: 0 });
  const lastNavigation = useRef(-1);
  const pendingNavigation = useRef(false);
  const wasActive = useRef(false);
  const layoutFrame = useRef<number | null>(null);
  const layoutSettled = useRef(false);
  const positionCallback = useRef(onReadingPosition);
  positionCallback.current = onReadingPosition;
  const pageCallback = useRef(onCurrentPageChange);
  pageCallback.current = onCurrentPageChange;
  const currentPageRef = useRef(currentPage);
  currentPageRef.current = currentPage;
  const textReady = useCallback(
    (number: number) => {
      if (number === currentPageRef.current) onTextLayerReady();
    },
    [onTextLayerReady],
  );

  useEffect(() => {
    // Let the visible canvas obtain its fonts and page data before background
    // dimension reads compete for Range requests on a slow connection.
    if (renderedDocument !== pdf) return;
    let cancelled = false;
    let next = 1;
    let complete = true;
    setMetadataReady(false);
    setMetadataSettled(false);
    const measured = Array<number>(pdf.numPages).fill(Math.SQRT2);
    // Page metadata is small; bounded reads avoid allocating canvases for the whole PDF.
    async function measure() {
      while (!cancelled && next <= pdf.numPages) {
        const number = next++;
        try {
          const proxy = await pdf.getPage(number);
          const viewport = proxy.getViewport({ scale: 1 });
          measured[number - 1] = viewport.height / viewport.width;
        } catch {
          complete = false;
          // The visible Page reports its own render failure; keep a navigable placeholder.
        }
      }
    }
    void Promise.all(Array.from({ length: Math.min(4, pdf.numPages) }, measure)).then(() => {
      if (!cancelled) {
        setRatios(measured);
        setMetadataReady(complete);
        setMetadataSettled(true);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [pdf, renderedDocument]);

  const contentTop = useCallback(() => {
    const scroll = scrollElement.current;
    const element = root.current;
    return scroll && element
      ? element.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop
      : 0;
  }, [scrollElement]);
  const measureVisible = useCallback(() => {
    const scroll = scrollElement.current;
    if (!active || !scroll || !scroll.clientHeight) return;
    if (
      !layoutSettled.current ||
      !wasActive.current ||
      lastNavigation.current !== navigation.request ||
      previousLayout.current !== pages
    )
      return;
    // Keep the logical target while page-dimension reads are still pending.
    // Estimated heights/browser clamping must never replace a saved page fraction with page 1.
    if (pendingNavigation.current)
      scroll.scrollTop = contentTop() + pdfAnchorOffset(pages, readingAnchor.current);
    const offset = scroll.scrollTop - contentTop();
    const actual = pdfScrollAnchor(pages, offset);
    const registered = selectionPages.current.get(actual.index + 1);
    const ready =
      metadataReady && !!registered && Math.abs(registered.viewport.width - width) < 0.01;
    // A failed metadata read disables persistence, not scrolling. Once reads settle,
    // this layout restoration is consumed even if a page cannot register its viewport.
    if (metadataSettled) pendingNavigation.current = false;
    if (ready) {
      readingAnchor.current = actual;
      positionCallback.current?.({ anchor: actual, navigationRequest: navigation.request });
    } else if (!pendingNavigation.current) readingAnchor.current = actual;
    const nextRange = visiblePdfPages(pages, offset, scroll.clientHeight);
    if (gesture.current?.dragging || gesture.current?.keyboard)
      retain(
        Math.min(rangeRef.current[0], nextRange[0]),
        Math.max(rangeRef.current[1], nextRange[1]),
      );
    setRange((previous) =>
      previous[0] === nextRange[0] && previous[1] === nextRange[1] ? previous : nextRange,
    );
    pageCallback.current(pageAtOffset(pages, offset + Math.min(120, scroll.clientHeight / 4)) + 1);
  }, [
    active,
    contentTop,
    pages,
    scrollElement,
    retain,
    metadataReady,
    metadataSettled,
    navigation.request,
    width,
    selectionPages,
  ]);
  measureRegisteredPage.current = measureVisible;

  useLayoutEffect(() => {
    const scroll = scrollElement.current;
    if (!scroll) return;
    if (!active) {
      wasActive.current = false;
      layoutSettled.current = false;
      if (layoutFrame.current !== null) cancelAnimationFrame(layoutFrame.current);
      layoutFrame.current = null;
      return;
    }
    const changed =
      lastNavigation.current !== navigation.request ||
      !wasActive.current ||
      previousLayout.current !== pages;
    if (lastNavigation.current !== navigation.request) {
      lastNavigation.current = navigation.request;
      readingAnchor.current = { index: navigation.page - 1, fraction: navigation.fraction ?? 0 };
      pendingNavigation.current = true;
      scroll.scrollTop = contentTop() + pdfAnchorOffset(pages, readingAnchor.current);
    } else if (!wasActive.current || previousLayout.current !== pages) {
      const top = contentTop();
      // The browser may already clamp scrollTop after a width reduction near the last page.
      scroll.scrollTop = top + pdfAnchorOffset(pages, readingAnchor.current);
    }
    previousLayout.current = pages;
    wasActive.current = true;
    if (changed) {
      // Parent layout effects can still change the reader's height (research → reading mode).
      // Their temporary full-document viewport clamps scrollTop to zero. Keep the anchor
      // until the next frame, then reapply it before any page-registration callback can save.
      pendingNavigation.current = true;
      layoutSettled.current = false;
      if (layoutFrame.current !== null) cancelAnimationFrame(layoutFrame.current);
      layoutFrame.current = requestAnimationFrame(() => {
        layoutFrame.current = null;
        layoutSettled.current = true;
        measureRegisteredPage.current();
      });
    } else measureVisible();
  }, [active, contentTop, measureVisible, navigation, pages, scrollElement]);

  useLayoutEffect(
    () => () => {
      if (layoutFrame.current !== null) cancelAnimationFrame(layoutFrame.current);
    },
    [],
  );

  useEffect(() => {
    const scroll = scrollElement.current;
    if (!scroll) return;
    let frame = 0;
    const schedule = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(measureVisible);
    };
    scroll.addEventListener('scroll', schedule, { passive: true });
    const observer = new ResizeObserver(schedule);
    observer.observe(scroll);
    schedule();
    return () => {
      scroll.removeEventListener('scroll', schedule);
      observer.disconnect();
      cancelAnimationFrame(frame);
    };
  }, [measureVisible, scrollElement]);

  useLayoutEffect(() => {
    const element =
      root.current?.querySelector<HTMLDivElement>(`[data-pdf-page="${currentPage}"]`) || null;
    if (pageElement.current !== element) {
      pageElement.current = element;
      onTextLayerReady();
    }
  }, [active, currentPage, range, width, machineLayout, pageElement, onTextLayerReady]);
  useLayoutEffect(
    () => () => {
      pageElement.current = null;
    },
    [pageElement],
  );

  return (
    <div
      className="continuous-pdf-pages"
      ref={root}
      onPointerDownCapture={(event) => {
        if (areaMode || event.button !== 0) return;
        const number = nodePage(event.target as Node);
        if (number === null) return;
        const anchor = event.shiftKey
          ? nodePage(window.getSelection()?.anchorNode || null)
          : number;
        gesture.current = { dragging: true, keyboard: false };
        retain(Math.min(number, anchor ?? number) - 1, Math.max(number, anchor ?? number) - 1);
      }}
    >
      {pages.map((layout, index) => (
        <div
          key={index}
          className="continuous-pdf-slot"
          style={{ height: layout.height, width }}
          aria-label={`第 ${index + 1} 页`}
        >
          {active &&
          ((index >= range[0] && index <= range[1]) ||
            (retained && index >= retained[0] && index <= retained[1])) ? (
            <RenderedPdfPage
              key={`${index}:${width}:${machineLayout?.layout_sha256 || 'native'}:${textLayerMode}`}
              pageNumber={index + 1}
              onRenderSettled={initialRenderSettled}
              width={width}
              onTextLayerReady={textReady}
              onPageInteraction={interact}
              areaMode={areaMode}
              machinePage={machineLayout?.pages[index]}
              textLayerMode={textLayerMode}
              machineLoading={machineLoading}
              decisions={decisions}
              canvas={index >= range[0] && index <= range[1]}
              registerSelectionPage={registerSelectionPage}
              onAreaSelected={onAreaSelected}
              renderHighlights={renderHighlights}
            />
          ) : (
            <div className="continuous-page-placeholder">第 {index + 1} 页</div>
          )}
        </div>
      ))}
    </div>
  );
}
