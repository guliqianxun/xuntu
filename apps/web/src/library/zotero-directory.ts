import type { Collection } from './library-state';

export type DirectoryFile = { name: string; size: number; webkitRelativePath: string };
export type ZoteroAttachment = {
  attachment_id: string;
  relative_path: string | null;
  title: string | null;
  collection_ids: string[];
};
export type ZoteroPreview = {
  session_id: string;
  source_id: string;
  collections: Collection[];
  attachments: ZoteroAttachment[];
};

export function selectZoteroDirectory<T extends DirectoryFile>(files: T[]) {
  const database = files.find((file) => {
    const parts = file.webkitRelativePath.split('/');
    return parts.length === 2 && parts[1] === 'zotero.sqlite';
  });
  if (!database) {
    const pickedStorage = files.some((file) => {
      const first = file.webkitRelativePath.split('/')[0]?.toLowerCase();
      return first === 'storage';
    });
    if (pickedStorage) {
      throw new Error(
        '您选中的是 storage 子文件夹；请返回上一级，选择直接包含 zotero.sqlite 和 storage 的 Zotero 根目录（本机使用也可切换至上方「本机 Zotero 直连」）。',
      );
    }
    throw new Error(
      '请选择直接包含 zotero.sqlite 和 storage 的 Zotero 数据目录，不要只选 storage。',
    );
  }
  const root = database.webkitRelativePath.split('/')[0];
  const selected = new Map(
    files
      .filter((file) => file.webkitRelativePath.startsWith(root + '/'))
      .map((file) => [file.webkitRelativePath.slice(root.length + 1), file]),
  );
  if (selected.get('zotero.sqlite-wal')?.size || selected.get('zotero.sqlite-journal')?.size) {
    throw new Error('Zotero 仍有未合并的数据库日志。请正常关闭 Zotero，再重新选择目录。');
  }
  if (database.size > 256 * 1024 * 1024) throw new Error('Zotero 数据库超过 256 MB 限制。');
  return { name: root, database, files: selected };
}

export function planZoteroUpload<T extends DirectoryFile>(
  preview: ZoteroPreview,
  files: Map<string, T>,
) {
  return preview.attachments.map((attachment) => {
    const file = attachment.relative_path ? files.get(attachment.relative_path) : undefined;
    const reason = !attachment.relative_path
      ? '链接附件不在 storage 中'
      : !file
        ? '本机没有此附件，请先在 Zotero 下载'
        : file.size > 80 * 1024 * 1024
          ? 'PDF 超过 80 MB 限制'
          : file.size === 0
            ? '附件为空文件'
            : '';
    return { ...attachment, file, reason };
  });
}
