const STRIP_EXTENSION_RE = /\.(?:pdf|html?|md|markdown|tex|txt|docx?|epub)$/i;
const NORMALIZE_NOISE_RE = /[\s\-_.:,;'"“”‘’()[\]{}?!·•—–/\\|]+/g;

export function normalizeStem(text: string): string {
  const stripped = text.trim().replace(STRIP_EXTENSION_RE, '');
  return stripped.toLowerCase().replace(NORMALIZE_NOISE_RE, '');
}

/**
 * Returns true when a stored filename essentially duplicates the paper title,
 * allowing row subtitles to omit redundant repeated text while keeping useful
 * filenames like arXiv IDs (e.g. `2611.18856v1.pdf`) visible.
 */
export function isRedundantFilename(title: string, filename: string | null | undefined): boolean {
  const cleanFile = (filename || '').trim();
  if (!cleanFile) return true;
  const normFile = normalizeStem(cleanFile);
  if (!normFile) return true;
  const normTitle = normalizeStem(title || '');
  if (!normTitle) return false;
  if (normTitle === normFile) return true;
  if (normTitle.length >= 16 && normFile.length >= 16) {
    const prefixLen = Math.min(24, normTitle.length, normFile.length);
    if (
      normFile.startsWith(normTitle.slice(0, prefixLen)) ||
      normTitle.startsWith(normFile.slice(0, prefixLen))
    ) {
      return true;
    }
  }
  return false;
}

export function formatPaperExpandLabel(childCount: number, isParsedReady: boolean): string | null {
  const count = Math.max(0, Math.floor(childCount));
  if (count === 0 && !isParsedReady) return null;
  if (count > 0 && isParsedReady) return `${count} 附件 · 素材`;
  if (count > 0) return `${count} 附件`;
  return '素材';
}
