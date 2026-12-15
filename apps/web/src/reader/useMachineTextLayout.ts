import { useEffect, useState } from 'react';
import { api, ApiError } from '../app/api';
import { readMachineTextLayout, type MachineTextLayout } from './machine-text-selection';

/** Loads the parser's selectable text layout; null until it matches the open paper and version. */
export function useMachineTextLayout({
  machineEnabled,
  paperId,
  sourceSha256,
  pageCount,
  machineTextVersion,
}: {
  machineEnabled: boolean;
  paperId: string;
  sourceSha256: string;
  pageCount: number;
  machineTextVersion?: string | null;
}) {
  const [machineData, setMachineData] = useState<{
    paperId: string;
    version: string | null | undefined;
    layout: MachineTextLayout;
  } | null>(null);
  const [machineError, setMachineError] = useState('');
  const [machineLoading, setMachineLoading] = useState(true);
  const machineLayout =
    machineEnabled &&
    machineData?.paperId === paperId &&
    machineData.version === machineTextVersion &&
    machineData.layout.source_sha256 === sourceSha256
      ? machineData.layout
      : null;
  useEffect(() => {
    if (!machineEnabled) {
      setMachineLoading(false);
      return;
    }
    const controller = new AbortController();
    let live = true;
    const timeout = window.setTimeout(() => controller.abort(), 15000);
    setMachineData(null);
    setMachineError('');
    setMachineLoading(true);
    api<unknown>(`/papers/${encodeURIComponent(paperId)}/machine-text`, {
      signal: controller.signal,
    })
      .then((value) => {
        const layout = readMachineTextLayout(value, sourceSha256, pageCount);
        if (live) setMachineData({ paperId, version: machineTextVersion, layout });
      })
      .catch((error) => {
        if (live && !(error instanceof ApiError && error.status === 404))
          setMachineError(
            `${error.name === 'AbortError' ? '文字准备超时。' : error.message} 继续使用原生 PDF 文字；图像页可框选区域。`,
          );
      })
      .finally(() => {
        window.clearTimeout(timeout);
        if (live) setMachineLoading(false);
      });
    return () => {
      live = false;
      window.clearTimeout(timeout);
      controller.abort();
    };
  }, [machineEnabled, paperId, sourceSha256, pageCount, machineTextVersion]);
  return { machineLayout, machineError, machineLoading };
}
