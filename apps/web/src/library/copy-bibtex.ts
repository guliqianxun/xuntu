import { copyAsyncTextToClipboard } from '../app/clipboard';

/** Puts one document's BibTeX entry on the clipboard, or throws with what to tell the reader. */
export async function copyPaperBibtex(paperId: string): Promise<void> {
  const { copied, text } = await copyAsyncTextToClipboard(async () => {
    const resp = await fetch(`/api/papers/${encodeURIComponent(paperId)}/bibtex`);
    if (!resp.ok) throw new Error(`导出 BibTeX 失败 (${resp.status})`);
    return resp.text();
  });
  if (!text.trim()) throw new Error('该文献未生成有效的 BibTeX 内容。');
  if (!copied) {
    throw new Error('浏览器阻止了剪贴板写入（非 HTTPS 页面常见），请改用批量「下载 .bib」。');
  }
}
