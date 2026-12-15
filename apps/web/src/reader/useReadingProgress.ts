import { useCallback, useEffect, useRef, useState } from 'react';
import {
  createProgressWriter,
  progressAtPosition,
  readReadingProgress,
  type ReadingIdentity,
  type ReadingPosition,
} from './reading-progress';

// PaperReader mounts a separate instance for each PDF identity, including these timers/refs.
export function useReadingProgress(identity: ReadingIdentity, active: boolean) {
  const [initial] = useState(() => readReadingProgress(identity));
  const [unavailable, setUnavailable] = useState(initial.unavailable);
  const [writer] = useState(() => createProgressWriter(identity, () => setUnavailable(true)));
  const [zoom, setZoom] = useState(initial.progress?.zoom ?? 1);
  const [page, setPage] = useState((initial.progress?.page_index ?? 0) + 1);
  const [navigation, setNavigation] = useState({
    page,
    fraction: initial.progress?.fraction ?? 0,
    request: 0,
  });
  const current = useRef({ active, zoom, navigationRequest: navigation.request });
  current.current = { active, zoom, navigationRequest: navigation.request };
  const navigate = useCallback(
    (target: number, fraction = 0) => {
      const next = Math.max(1, Math.min(identity.pageCount, target));
      const request = ++current.current.navigationRequest;
      setPage(next);
      setNavigation({ page: next, fraction, request });
    },
    [identity.pageCount],
  );
  const onReadingPosition = useCallback(
    (position: ReadingPosition) => {
      const value = progressAtPosition(identity, position, current.current);
      if (!value) return;
      writer.record(value);
    },
    [identity, writer],
  );
  useEffect(() => {
    const flush = () => writer.flush();
    window.addEventListener('pagehide', flush);
    return () => {
      window.removeEventListener('pagehide', flush);
      writer.flush();
    };
  }, [writer]);
  return {
    page,
    setPage,
    navigation,
    navigate,
    zoom,
    setZoom,
    onReadingPosition,
    progressNotice: unavailable ? '本次阅读位置无法保存在此浏览器' : '',
  };
}
