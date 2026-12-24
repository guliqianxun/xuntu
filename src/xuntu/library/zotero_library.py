"""Read a consistent, read-only Zotero SQLite snapshot; never infer collections from paths."""

import hashlib
import re
import shutil
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from xuntu.parsing.doi_lookup import normalize_issns


class ZoteroLibraryError(ValueError):
    pass


def zotero_source_id(database: Path) -> str:
    return hashlib.sha256(str(database.resolve()).encode()).hexdigest()[:20]


def _table_columns(db: sqlite3.Connection, table_name: str) -> set[str]:
    return {row["name"] for row in db.execute(f"PRAGMA table_info({table_name})")}


def _strip_html(raw: str | None) -> str:
    if not raw:
        return ""
    import html as _html

    text = re.sub(r"(?i)<br\s*/?>", "\n", raw)
    text = re.sub(r"(?i)</(?:p|div|li|h[1-6]|blockquote)>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = _html.unescape(text)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


_CITATION_KEY_RE = re.compile(
    r"(?:Citation\s*Key|tex\.citation-key)\s*[:=]\s*([A-Za-z0-9_.:-]+)",
    re.IGNORECASE,
)
_ARXIV_EXTRA_RE = re.compile(
    r"(?:arXiv\s*[:=]\s*|arxiv\.org/(?:abs|html|pdf)/)((?:\d{4}\.\d{4,5}|[a-z\-]+/\d{7})(?:v\d+)?)",
    re.IGNORECASE,
)
_STOPWORDS = frozenset({"a", "an", "the", "on", "of", "in", "for", "to", "with", "via", "and"})
_ZOTERO_ANNOTATION_TYPES = {
    1: "highlight",
    "1": "highlight",
    "highlight": "highlight",
    2: "note",
    "2": "note",
    "note": "note",
    3: "image",
    "3": "image",
    "image": "image",
    4: "ink",
    "4": "ink",
    "ink": "ink",
    5: "underline",
    "5": "underline",
    "underline": "underline",
    6: "text",
    "6": "text",
    "text": "text",
}


def normalize_zotero_annotation_type(raw_type: object) -> str:
    """Normalize Zotero integer (1..6) or string annotation types into Xuntu type names."""
    if isinstance(raw_type, bool):
        return "highlight"
    if isinstance(raw_type, int):
        return _ZOTERO_ANNOTATION_TYPES.get(raw_type, str(raw_type))
    cleaned = str(raw_type if raw_type is not None else "highlight").strip().lower()
    return _ZOTERO_ANNOTATION_TYPES.get(cleaned, cleaned or "highlight")


def build_citation_key(
    authors: list[str],
    year: str | int | None,
    title: str | None,
    extra: str | None = None,
) -> str | None:
    if extra:
        m = _CITATION_KEY_RE.search(extra)
        if m:
            return m.group(1).strip()
    surname = ""
    if authors:
        first = authors[0].strip()
        if "," in first:
            surname = first.split(",", 1)[0].strip()
        else:
            parts = first.split()
            surname = parts[-1] if parts else ""
    surname_clean = re.sub(r"[^a-z0-9]", "", surname.lower()) or "paper"
    year_clean = re.sub(r"[^0-9]", "", str(year or ""))[:4] or "nd"
    word_clean = ""
    for tok in re.findall(r"[A-Za-z0-9]+", (title or "").lower()):
        if tok not in _STOPWORDS and len(tok) >= 2:
            word_clean = tok
            break
    if not surname_clean and not word_clean:
        return None
    return f"{surname_clean}{year_clean}{word_clean}"


def _query_zotero_tables(
    db_path: Path, *, uploaded: bool, immutable: bool
) -> tuple[str | None, list, list, set, list, list, list, list, list, list, list]:
    query_suffix = "?mode=ro" + ("&immutable=1" if uploaded or immutable else "")
    with closing(
        sqlite3.connect(
            db_path.resolve().as_uri() + query_suffix,
            uri=True,
            timeout=0.05 if not uploaded and not immutable else 3,
        )
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only = ON")
        tables = {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE '%VIRTUAL%'"
            )
        }
        uploaded_source_id: str | None = None
        if uploaded:
            db.execute("PRAGMA trusted_schema = OFF")
            deadline = time.monotonic() + 15
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
            required = {
                "settings",
                "libraries",
                "groups",
                "collections",
                "deletedCollections",
                "collectionItems",
                "itemAttachments",
                "items",
                "deletedItems",
                "itemData",
                "fields",
                "itemDataValues",
            }
            if not required <= tables:
                raise ZoteroLibraryError("请选择完整的 Zotero 数据目录；数据库缺少必要的表")
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ZoteroLibraryError("Zotero 数据库不完整，请关闭 Zotero 后重新选择目录")
            key = db.execute(
                "SELECT value FROM settings WHERE setting='account' AND key='localUserKey'"
            ).fetchone()
            if (
                not key
                or not isinstance(key[0], str)
                or not re.fullmatch(r"[A-Za-z0-9]{8}", key[0])
            ):
                raise ZoteroLibraryError(
                    "数据库缺少 Zotero 文库标识，请在 Zotero 中打开后关闭，再选择目录"
                )
            uploaded_source_id = hashlib.sha256(("browser-zotero:" + key[0]).encode()).hexdigest()[
                :20
            ]
        db.execute("BEGIN")
        libraries = list(
            db.execute("""
            SELECT l.libraryID, l.type, g.name FROM libraries l
            LEFT JOIN groups g ON l.libraryID = g.libraryID
        """)
        )
        rows = list(db.execute("SELECT * FROM collections"))
        deleted = {row[0] for row in db.execute("SELECT collectionID FROM deletedCollections")}
        # A deleted ancestor hides the entire branch, including corrupt/partial trash states.
        while True:
            descendants = {
                row["collectionID"] for row in rows if row["parentCollectionID"] in deleted
            }
            if descendants <= deleted:
                break
            deleted.update(descendants)
        rows = [row for row in rows if row["collectionID"] not in deleted]
        memberships = list(db.execute("SELECT collectionID, itemID FROM collectionItems"))
        attachments = list(
            db.execute("""
            SELECT a.itemID, a.parentItemID, a.path, a.contentType, i.key, i.libraryID
            FROM itemAttachments a JOIN items i ON a.itemID = i.itemID
            WHERE a.itemID NOT IN (SELECT itemID FROM deletedItems)
              AND (a.parentItemID IS NULL OR
                   a.parentItemID NOT IN (SELECT itemID FROM deletedItems))
        """)
        )
        values = list(
            db.execute("""
            SELECT d.itemID, f.fieldName, v.value FROM itemData d
            JOIN fields f ON d.fieldID = f.fieldID
            JOIN itemDataValues v ON d.valueID = v.valueID
            WHERE f.fieldName IN (
                'title', 'date', 'DOI', 'publicationTitle', 'proceedingsTitle',
                'journalAbbreviation', 'volume', 'issue', 'pages', 'url',
                'abstractNote', 'extra', 'ISSN'
            )
        """)
        )
        creators: list = []
        if {"itemCreators", "creators"} <= tables:
            creator_cols = _table_columns(db, "creators")
            first_expr = "c.firstName" if "firstName" in creator_cols else "''"
            last_expr = "c.lastName" if "lastName" in creator_cols else "''"
            mode_expr = "c.fieldMode" if "fieldMode" in creator_cols else "0"
            creators = list(
                db.execute(f"""
                SELECT ic.itemID, {first_expr} AS firstName, {last_expr} AS lastName,
                       {mode_expr} AS fieldMode
                FROM itemCreators ic
                JOIN creators c ON ic.creatorID = c.creatorID
                ORDER BY ic.itemID, ic.orderIndex
            """)
            )
        tags: list = []
        if {"itemTags", "tags"} <= tables:
            tags = list(
                db.execute("""
                SELECT it.itemID, t.name
                FROM itemTags it
                JOIN tags t ON it.tagID = t.tagID
                ORDER BY it.itemID, t.name
            """)
            )
        annotations: list = []
        if "itemAnnotations" in tables:
            ann_cols = _table_columns(db, "itemAnnotations")
            if {"itemID", "parentItemID", "type", "position"} <= ann_cols:
                author_expr = "a.authorName" if "authorName" in ann_cols else "''"
                text_expr = "a.text" if "text" in ann_cols else "''"
                comment_expr = "a.comment" if "comment" in ann_cols else "''"
                color_expr = "a.color" if "color" in ann_cols else "'#ffd400'"
                label_expr = "a.pageLabel" if "pageLabel" in ann_cols else "NULL"
                sort_expr = "a.sortIndex" if "sortIndex" in ann_cols else "''"
                annotations = list(
                    db.execute(f"""
                    SELECT a.itemID, a.parentItemID, a.type, {author_expr} AS authorName,
                           {text_expr} AS text, {comment_expr} AS comment,
                           {color_expr} AS color, {label_expr} AS pageLabel,
                           {sort_expr} AS sortIndex, a.position, i.key
                    FROM itemAnnotations a
                    JOIN items i ON a.itemID = i.itemID
                    WHERE a.itemID NOT IN (SELECT itemID FROM deletedItems)
                    ORDER BY a.parentItemID, {sort_expr}, a.itemID
                """)
                )
        notes: list = []
        if "itemNotes" in tables:
            note_cols = _table_columns(db, "itemNotes")
            if {"itemID", "parentItemID", "note"} <= note_cols:
                title_expr = "n.title" if "title" in note_cols else "''"
                notes = list(
                    db.execute(f"""
                    SELECT n.itemID, n.parentItemID, n.note, {title_expr} AS title, i.key
                    FROM itemNotes n
                    JOIN items i ON n.itemID = i.itemID
                    WHERE n.itemID NOT IN (SELECT itemID FROM deletedItems)
                    ORDER BY n.itemID
                """)
                )
    return (
        uploaded_source_id,
        libraries,
        rows,
        deleted,
        memberships,
        attachments,
        values,
        creators,
        tags,
        annotations,
        notes,
    )


def read_zotero(database: Path, library: Path, *, uploaded: bool = False) -> dict:
    source_id = zotero_source_id(database)
    try:
        try:
            (
                uploaded_id,
                libraries,
                rows,
                _,
                memberships,
                attachments,
                values,
                creators,
                tags,
                annotations,
                notes,
            ) = _query_zotero_tables(database, uploaded=uploaded, immutable=False)
        except sqlite3.OperationalError as exc:
            # Zotero Desktop holds a file lock on zotero.sqlite while open on Windows.
            # Read a temporary snapshot copy without modifying or locking Zotero's files.
            if uploaded or "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                raise
            if not database.is_file():
                raise
            with TemporaryDirectory(prefix="xuntu-zotero-ro-") as temp_dir:
                copied = Path(temp_dir) / database.name
                shutil.copyfile(database, copied)
                wal = Path(str(database) + "-wal")
                if wal.is_file() and wal.stat().st_size > 0:
                    shutil.copyfile(wal, Path(str(copied) + "-wal"))
                    try:
                        with closing(sqlite3.connect(copied, timeout=3)) as replay_db:
                            replay_db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    except sqlite3.Error:
                        pass
                (
                    uploaded_id,
                    libraries,
                    rows,
                    _,
                    memberships,
                    attachments,
                    values,
                    creators,
                    tags,
                    annotations,
                    notes,
                ) = _query_zotero_tables(copied, uploaded=False, immutable=True)
        if uploaded_id is not None:
            source_id = uploaded_id
    except ZoteroLibraryError:
        raise
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise ZoteroLibraryError(
            "无法读取 Zotero 分类，请检查 zotero.sqlite 路径、读取权限和数据库版本；"
            "已有分类与阅读记录已保留"
        ) from exc

    prefix = f"zotero:{source_id}:"
    roots = {row["libraryID"]: prefix + str(row["libraryID"]) + ":root" for row in libraries}
    collections = [
        {
            "id": roots[row["libraryID"]],
            "name": row["name"]
            or ("我的文库" if row["type"] == "user" else f"文库 {row['libraryID']}"),
            "parent_id": None,
            "source_id": source_id,
        }
        for row in libraries
        if row["type"] in ("user", "group")
    ]
    active_roots = {row["id"] for row in collections}
    rows = [row for row in rows if roots.get(row["libraryID"]) in active_roots]
    keys = {row["collectionID"]: prefix + str(row["libraryID"]) + ":" + row["key"] for row in rows}
    library_ids = {row["collectionID"]: row["libraryID"] for row in rows}
    for row in rows:
        parent = row["parentCollectionID"]
        if parent is not None and library_ids.get(parent) != row["libraryID"]:
            raise ZoteroLibraryError("Zotero 分类的父子关系不完整；已有分类已保留")
        collections.append(
            {
                "id": keys[row["collectionID"]],
                "name": row["collectionName"],
                "parent_id": keys[parent] if parent is not None else roots[row["libraryID"]],
                "source_id": source_id,
            }
        )
    parents = {row["id"]: row["parent_id"] for row in collections}
    for ident in parents:
        seen = set()
        cursor = ident
        while cursor is not None:
            if cursor in seen:
                raise ZoteroLibraryError("Zotero 分类存在循环关系；已有分类已保留")
            seen.add(cursor)
            cursor = parents[cursor]

    by_item: dict[int, set[str]] = defaultdict(set)
    for row in memberships:
        if row["collectionID"] in keys:
            by_item[row["itemID"]].add(keys[row["collectionID"]])
    metadata: dict[int, dict] = defaultdict(dict)
    for row in values:
        metadata[row["itemID"]][row["fieldName"]] = row["value"]

    authors_by_item: dict[int, list[str]] = defaultdict(list)
    for row in creators:
        first = str(row["firstName"] or "").strip()
        last = str(row["lastName"] or "").strip()
        if int(row["fieldMode"] or 0) == 1 or not first:
            full = last or first
        elif not last:
            full = first
        else:
            full = f"{first} {last}"
        if full and full not in authors_by_item[row["itemID"]]:
            authors_by_item[row["itemID"]].append(full)

    tags_by_item: dict[int, list[str]] = defaultdict(list)
    for row in tags:
        name = str(row["name"] or "").strip()
        if name and name not in tags_by_item[row["itemID"]]:
            tags_by_item[row["itemID"]].append(name)

    annotations_by_attachment: dict[int, list[dict]] = defaultdict(list)
    for row in annotations:
        annotations_by_attachment[row["parentItemID"]].append(
            {
                "key": str(row["key"]),
                "type": normalize_zotero_annotation_type(row["type"]),
                "authorName": str(row["authorName"] or ""),
                "text": str(row["text"] or ""),
                "comment": str(row["comment"] or ""),
                "color": str(row["color"] or "#ffd400"),
                "pageLabel": row["pageLabel"],
                "sortIndex": str(row["sortIndex"] or ""),
                "position": row["position"],
            }
        )

    notes_by_parent: dict[int, list[dict]] = defaultdict(list)
    for row in notes:
        body = _strip_html(row["note"])
        title = str(row["title"] or "").strip()
        if not body and not title:
            continue
        notes_by_parent[row["parentItemID"]].append(
            {
                "key": str(row["key"]),
                "title": title or (body.splitlines()[0][:60] if body else "Zotero 笔记"),
                "body": body or title,
            }
        )

    result = []
    skipped = 0
    library_root = None if uploaded else library.resolve()
    storage_root = None if uploaded else (database.parent / "storage").resolve()
    for row in attachments:
        stored_path = row["path"] or ""
        if row["contentType"] != "application/pdf" and not stored_path.lower().endswith(".pdf"):
            continue
        root = roots.get(row["libraryID"])
        if root not in active_roots:
            continue
        parent = row["parentItemID"] or row["itemID"]
        info = metadata[parent]
        att_info = metadata[row["itemID"]]
        title_val = info.get("title") or att_info.get("title")
        year_match = re.search(r"\b(?:19|20)\d{2}\b", str(info.get("date", "")))
        year_val = year_match.group() if year_match else None
        authors = authors_by_item.get(parent) or authors_by_item.get(row["itemID"]) or []
        extra = str(info.get("extra") or "")
        url_val = str(info.get("url") or "")
        arxiv_match = _ARXIV_EXTRA_RE.search(extra) or _ARXIV_EXTRA_RE.search(url_val)
        arxiv_id = arxiv_match.group(1) if arxiv_match else None
        doi_raw = str(info.get("DOI") or "").strip()
        doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi_raw, flags=re.IGNORECASE) or None
        venue = str(
            info.get("publicationTitle")
            or info.get("proceedingsTitle")
            or info.get("journalAbbreviation")
            or ""
        ).strip() or ("arXiv" if arxiv_id else None)
        abstract = str(info.get("abstractNote") or "").strip() or None
        citation_key = build_citation_key(authors, year_val, title_val, extra)
        item_tags = list(
            dict.fromkeys([*tags_by_item.get(parent, []), *tags_by_item.get(row["itemID"], [])])
        )
        merged_notes: list[dict] = []
        seen_note_keys: set[str] = set()
        for note_item in [
            *notes_by_parent.get(parent, []),
            *notes_by_parent.get(row["itemID"], []),
        ]:
            if note_item["key"] not in seen_note_keys:
                seen_note_keys.add(note_item["key"])
                merged_notes.append(note_item)

        entry = {
            "attachment_id": str(row["libraryID"]) + ":" + row["key"],
            "collection_ids": sorted(by_item[parent] | by_item[row["itemID"]] | {root}),
            "title": title_val,
            "year": year_val,
            "authors": authors,
            "author": "; ".join(authors) if authors else None,
            "venue": venue,
            "issn": normalize_issns(info.get("ISSN")),
            "doi": doi,
            "arxiv_id": arxiv_id,
            "abstract": abstract,
            "citation_key": citation_key,
            "tags": item_tags,
            "zotero_annotations": annotations_by_attachment.get(row["itemID"], []),
            "zotero_notes": merged_notes,
            "path": None,
        }
        if uploaded:
            # Client database paths must never cause any server filesystem access.
            relative = stored_path.removeprefix("storage:")
            safe = (
                stored_path.startswith("storage:")
                and re.fullmatch(r"[A-Z0-9]{8}", row["key"])
                and "\\" not in relative
                and not any(ord(char) < 32 for char in relative)
                and all(part not in ("", ".", "..") for part in relative.split("/"))
            )
            entry["relative_path"] = f"storage/{row['key']}/{relative}" if safe else None
            if not safe:
                skipped += 1
            result.append(entry)
            continue
        # Imported attachments are located beside the database, not by filename search.
        # Absolute linked files are accepted only inside the configured library boundary.
        assert library_root is not None and storage_root is not None
        try:
            resolved = None
            if stored_path.startswith("storage:") and re.fullmatch(r"[A-Z0-9]{8}", row["key"]):
                directory = storage_root / row["key"]
                if not directory.is_symlink():
                    candidate = (directory / stored_path.removeprefix("storage:")).resolve()
                    if candidate.is_relative_to(directory):
                        resolved = candidate
            elif stored_path.startswith("attachments:"):
                relative_attachment = stored_path.removeprefix("attachments:").lstrip("/\\")
                if relative_attachment and not any(ord(c) < 32 for c in relative_attachment):
                    candidate = (library_root / relative_attachment).resolve()
                    if candidate.is_relative_to(library_root):
                        resolved = candidate
            elif Path(stored_path).is_absolute():
                candidate = Path(stored_path).resolve()
                if candidate.is_relative_to(library_root) or candidate.is_relative_to(storage_root):
                    resolved = candidate
            if resolved is not None and resolved.is_file():
                entry["path"] = str(resolved)
            else:
                skipped += 1
        except (OSError, RuntimeError):
            skipped += 1
        result.append(entry)
    return {
        "source_id": source_id,
        "collections": collections,
        "attachments": result,
        "skipped": skipped,
    }
