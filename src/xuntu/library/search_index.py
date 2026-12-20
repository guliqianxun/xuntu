"""SQLite FTS5 search index and hybrid Chinese/English scoring for local papers."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from xuntu.core.paper_types import is_web_paper, paper_origin_url, paper_source_domain
from xuntu.library.custom_fields import (
    load_projection_inputs,
    resolve_paper_fields,
    search_text,
)
from xuntu.library.organization import organization
from xuntu.library.paper_critique import flagged_paper_ids
from xuntu.library.paper_hierarchy import table_exists
from xuntu.parsing.parse_artifacts import CANONICAL_PROVIDERS, load_verified_parse
from xuntu.parsing.web_snapshot import (
    WebSnapshotError,
    block_searchable_text,
    load_verified_web_snapshot,
)

_TOKEN_RE = re.compile(r"[A-Za-z0-9_.\-/]+|[\u4e00-\u9fff]+")
_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9]{2,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

FTS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS paper_search_state (
    paper_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS paper_search_fts USING fts5(
    paper_id UNINDEXED,
    chunk_kind UNINDEXED,
    weight UNINDEXED,
    page UNINDEXED,
    block_id UNINDEXED,
    content,
    tokenize='unicode61 remove_diacritics 2'
);
"""


def ensure_search_schema(db: sqlite3.Connection) -> None:
    db.executescript(FTS_SCHEMA_SQL)


def tokenize_query(query: str) -> list[str]:
    normalized = " ".join(query.strip().lower().split())
    if not normalized:
        return []
    tokens: list[str] = [normalized]
    for match in _TOKEN_RE.findall(normalized):
        if match not in tokens:
            tokens.append(match)
        if any("\u4e00" <= ch <= "\u9fff" for ch in match) and len(match) > 2:
            for idx in range(len(match) - 1):
                gram = match[idx : idx + 2]
                if gram not in tokens:
                    tokens.append(gram)
    return tokens


def score_text(text: str, full_query: str, terms: list[str]) -> int:
    if not text:
        return 0
    lowered = text.lower()
    score = 0
    if full_query and full_query in lowered:
        score += 14
    for term in terms:
        if term == full_query:
            continue
        if term in lowered:
            score += 4 if len(term) >= 4 else 2
    return score


def snippet_for_terms(text: str, terms: list[str], max_len: int = 220) -> str:
    compact = " ".join(text.split())
    if len(compact) <= max_len:
        return compact
    lowered = compact.lower()
    pos = -1
    for term in terms:
        found = lowered.find(term)
        if found != -1:
            pos = found
            break
    if pos == -1:
        return compact[: max_len - 1] + "…"
    start = max(0, pos - 55)
    end = min(len(compact), start + max_len)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(compact) else ""
    return f"{prefix}{compact[start:end]}{suffix}"


def _block_text_and_page(block: dict[str, Any]) -> tuple[str, int | None, str | None]:
    parts: list[str] = []
    for key in ("title", "text", "markdown", "caption", "latex"):
        val = block.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    page = block.get("page") if isinstance(block.get("page"), int) else None
    block_id = block.get("id") if isinstance(block.get("id"), str) else None
    return "\n".join(parts), page, block_id


def load_pdf_blocks_safe(data_root: Path, paper: dict[str, Any]) -> list[dict[str, Any]]:
    if paper.get("parser_provider") in CANONICAL_PROVIDERS and paper.get("state") == "ready":
        try:
            parsed = load_verified_parse(data_root, paper)
            return list(parsed.blocks)
        except ValueError:
            pass
    doc_path = data_root / str(paper.get("id") or "") / "document.json"
    if doc_path.is_file():
        try:
            payload = json.loads(doc_path.read_text(encoding="utf-8"))
            if isinstance(payload, list):
                return [item for item in payload if isinstance(item, dict)]
        except (OSError, ValueError):
            return []
    return []


def iter_paper_chunks(
    data_root: Path,
    db: sqlite3.Connection,
    paper: dict[str, Any],
    collection_names: list[str],
    fields_text: str,
) -> Iterator[dict[str, Any]]:
    """`fields_text`: the paper's custom field values as shown (tags, rule-derived labels…)."""
    authors_list = paper.get("authors") or []
    authors_str = " ".join(str(a) for a in authors_list if a)
    meta_parts = [
        str(paper.get("title") or ""),
        str(paper.get("filename") or ""),
        str(paper.get("author") or ""),
        authors_str,
        str(paper.get("year") or ""),
        str(paper.get("venue") or ""),
        str(paper.get("doi") or ""),
        str(paper.get("arxiv_id") or ""),
        str(paper.get("citation_key") or ""),
        str(paper.get("abstract") or ""),
        fields_text,
        paper_origin_url(paper) or "",
        paper_source_domain(paper),
        " ".join(collection_names),
    ]
    meta_text = " ".join(part for part in meta_parts if part)
    if meta_text:
        yield {
            "kind": "metadata",
            "weight": 3,
            "text": meta_text,
            "page": None,
            "block_id": None,
        }

    if is_web_paper(paper):
        try:
            snapshot = load_verified_web_snapshot(data_root, paper)
            for block in snapshot.get("blocks") or []:
                if not isinstance(block, dict):
                    continue
                text = block_searchable_text(block)
                if text:
                    yield {
                        "kind": f"web_{block.get('kind', 'block')}",
                        "weight": 2 if block.get("kind") == "heading" else 1,
                        "text": text,
                        "page": None,
                        "block_id": block.get("id") or block.get("block_id"),
                    }
        except (WebSnapshotError, OSError, ValueError):
            pass
    else:
        for block in load_pdf_blocks_safe(data_root, paper):
            text, page, block_id = _block_text_and_page(block)
            if text:
                btype = str(block.get("type") or "block")
                yield {
                    "kind": f"pdf_{btype}",
                    "weight": 2 if "heading" in btype or "title" in btype else 1,
                    "text": text,
                    "page": page,
                    "block_id": block_id,
                }

    pid = paper["id"]
    if table_exists(db, "highlights") and table_exists(db, "material_snapshots"):
        rows = db.execute(
            """
            SELECT h.quote, h.comment
            FROM highlights h
            JOIN material_snapshots ms ON ms.id = h.snapshot_id
            WHERE ms.material_id = ?
            """,
            (pid,),
        ).fetchall()
        for row in rows:
            combined = " ".join(
                part.strip() for part in (row["quote"], row["comment"]) if part and part.strip()
            )
            if combined:
                yield {
                    "kind": "highlight",
                    "weight": 2,
                    "text": combined,
                    "page": None,
                    "block_id": None,
                }

    if table_exists(db, "claims"):
        for row in db.execute(
            "SELECT title, summary, detail_markdown FROM claims WHERE material_id = ?",
            (pid,),
        ).fetchall():
            combined = " ".join(
                part.strip()
                for part in (row["title"], row["summary"], row["detail_markdown"])
                if part and part.strip()
            )
            if combined:
                yield {
                    "kind": "claim",
                    "weight": 2,
                    "text": combined,
                    "page": None,
                    "block_id": None,
                }

    if table_exists(db, "atomic_units"):
        for row in db.execute(
            "SELECT title, body_json FROM atomic_units WHERE material_id = ? AND review_state != 'archived'",
            (pid,),
        ).fetchall():
            combined = f"{row['title']} {row['body_json']}".strip()
            if combined:
                yield {
                    "kind": "workbench_unit",
                    "weight": 2,
                    "text": combined,
                    "page": None,
                    "block_id": None,
                }

    if table_exists(db, "material_overviews"):
        overview = db.execute(
            "SELECT recall, framework_json FROM material_overviews WHERE material_id = ?",
            (pid,),
        ).fetchone()
        if overview is not None:
            combined = f"{overview['recall']} {overview['framework_json']}".strip()
            if combined:
                yield {
                    "kind": "overview",
                    "weight": 2,
                    "text": combined,
                    "page": None,
                    "block_id": None,
                }


def _paper_fingerprint(
    db: sqlite3.Connection,
    paper: dict[str, Any],
    collection_names: list[str],
    fields_text: str,
) -> str:
    pid = paper["id"]
    hl_stat = (0, 0.0)
    if table_exists(db, "highlights") and table_exists(db, "material_snapshots"):
        row = db.execute(
            """
            SELECT COUNT(*), COALESCE(MAX(h.updated_at), 0)
            FROM highlights h
            JOIN material_snapshots ms ON ms.id = h.snapshot_id
            WHERE ms.material_id = ?
            """,
            (pid,),
        ).fetchone()
        if row:
            hl_stat = (int(row[0]), float(row[1]))
    claim_count = 0
    if table_exists(db, "claims"):
        claim_count = int(
            db.execute("SELECT COUNT(*) FROM claims WHERE material_id = ?", (pid,)).fetchone()[0]
        )
    unit_stat = (0, 0.0)
    if table_exists(db, "atomic_units"):
        row = db.execute(
            "SELECT COUNT(*), COALESCE(MAX(updated_at), 0) FROM atomic_units WHERE material_id = ?",
            (pid,),
        ).fetchone()
        if row:
            unit_stat = (int(row[0]), float(row[1]))
    overview_ts = 0.0
    if table_exists(db, "material_overviews"):
        row = db.execute(
            "SELECT updated_at FROM material_overviews WHERE material_id = ?", (pid,)
        ).fetchone()
        if row:
            overview_ts = float(row[0])

    raw = json.dumps(
        {
            "updated_at": paper.get("updated_at"),
            "state": paper.get("state"),
            "snap": paper.get("structure_snapshot"),
            "title": paper.get("title"),
            "authors": paper.get("authors"),
            "doi": paper.get("doi"),
            "citation_key": paper.get("citation_key"),
            "cols": collection_names,
            "hl": hl_stat,
            "claims": claim_count,
            "units": unit_stat,
            "overview": overview_ts,
            # What the paper is found by through its fields; a schema change that alters none of
            # it (renaming a group) re-indexes nothing.
            "cf": fields_text,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def sync_search_index(
    db: sqlite3.Connection,
    data_root: Path,
    papers: dict[str, dict[str, Any]],
    paper_col_names: dict[str, list[str]],
) -> None:
    ensure_search_schema(db)
    existing = {
        row["paper_id"]: row["fingerprint"]
        for row in db.execute("SELECT paper_id, fingerprint FROM paper_search_state")
    }
    stale_ids = [pid for pid in existing if pid not in papers]
    for pid in stale_ids:
        db.execute("DELETE FROM paper_search_fts WHERE paper_id = ?", (pid,))
        db.execute("DELETE FROM paper_search_state WHERE paper_id = ?", (pid,))

    now = time.time()
    # A rule or alias edit changes what a paper is found by without touching the paper.
    definitions, aliases, rules, manual = load_projection_inputs(db)
    projection = resolve_paper_fields(papers.values(), definitions, aliases, rules, manual)
    for pid, paper in papers.items():
        cols = paper_col_names.get(pid, [])
        fields_text = search_text(projection.get(str(paper.get("id")), {}), definitions)
        fp = _paper_fingerprint(db, paper, cols, fields_text)
        if existing.get(pid) == fp:
            continue
        db.execute("DELETE FROM paper_search_fts WHERE paper_id = ?", (pid,))
        rows_to_insert = []
        for chunk in iter_paper_chunks(data_root, db, paper, cols, fields_text):
            rows_to_insert.append(
                (
                    pid,
                    chunk["kind"],
                    str(chunk["weight"]),
                    str(chunk["page"]) if chunk["page"] is not None else "",
                    chunk["block_id"] or "",
                    chunk["text"],
                )
            )
        if rows_to_insert:
            db.executemany(
                "INSERT INTO paper_search_fts (paper_id, chunk_kind, weight, page, block_id, content) VALUES (?, ?, ?, ?, ?, ?)",
                rows_to_insert,
            )
        db.execute(
            """
            INSERT INTO paper_search_state (paper_id, fingerprint, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(paper_id) DO UPDATE SET
                fingerprint = excluded.fingerprint,
                updated_at = excluded.updated_at
            """,
            (pid, fp, now),
        )


def search_indexed_chunks(
    db: sqlite3.Connection,
    data_root: Path,
    papers: dict[str, dict[str, Any]],
    paper_col_names: dict[str, list[str]],
    query: str,
    allowed_paper_ids: set[str] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Retrieve matching chunks per paper using SQLite FTS5 (with CJK substring fallback)."""
    sync_search_index(db, data_root, papers, paper_col_names)
    terms = tokenize_query(query)
    if not terms:
        return {}

    ascii_words = _ASCII_WORD_RE.findall(query.lower())
    has_cjk = bool(_CJK_RE.search(query))

    candidates: dict[str, list[dict[str, Any]]] = {}
    if ascii_words and not has_cjk:
        fts_expr = " OR ".join(f'"{w}"*' for w in ascii_words[:8])
        try:
            rows = db.execute(
                """
                SELECT paper_id, chunk_kind, weight, page, block_id, content
                FROM paper_search_fts
                WHERE paper_search_fts MATCH ?
                ORDER BY bm25(paper_search_fts)
                LIMIT 500
                """,
                (fts_expr,),
            ).fetchall()
            for row in rows:
                pid = row["paper_id"]
                if allowed_paper_ids is not None and pid not in allowed_paper_ids:
                    continue
                candidates.setdefault(pid, []).append(
                    {
                        "kind": row["chunk_kind"],
                        "weight": int(row["weight"]),
                        "page": int(row["page"]) if row["page"] else None,
                        "block_id": row["block_id"] or None,
                        "text": row["content"],
                    }
                )
            return candidates
        except sqlite3.OperationalError:
            pass

    # Hybrid fallback (handles CJK bigrams and mixed punctuation tokens accurately).
    sub_clauses = ["LOWER(content) LIKE ?" for _ in terms[:10]]
    sql = f"SELECT paper_id, chunk_kind, weight, page, block_id, content FROM paper_search_fts WHERE ({' OR '.join(sub_clauses)}) LIMIT 800"
    params = [f"%{t}%" for t in terms[:10]]
    for row in db.execute(sql, params):
        pid = row["paper_id"]
        if allowed_paper_ids is not None and pid not in allowed_paper_ids:
            continue
        candidates.setdefault(pid, []).append(
            {
                "kind": row["chunk_kind"],
                "weight": int(row["weight"]),
                "page": int(row["page"]) if row["page"] else None,
                "block_id": row["block_id"] or None,
                "text": row["content"],
            }
        )
    return candidates


def load_library_state(
    db: sqlite3.Connection,
    *,
    exclude_flagged: bool = False,
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, Any],
    dict[str, dict[str, Any]],
    dict[str, list[str]],
    dict[str, set[str]],
]:
    """`papers, organization, collections by id, collection names per paper, collection ids per paper`."""
    if table_exists(db, "collections"):
        org = organization(db)
    else:
        org = {"version": 0, "collections": [], "memberships": []}

    col_by_id = {row["id"]: row for row in org["collections"]}
    paper_col_ids: dict[str, set[str]] = {}
    paper_col_names: dict[str, list[str]] = {}
    for membership in org["memberships"]:
        pid = membership["paper_id"]
        cid = membership["collection_id"]
        paper_col_ids.setdefault(pid, set()).add(cid)
        col = col_by_id.get(cid)
        if col is not None:
            names = paper_col_names.setdefault(pid, [])
            if col["name"] not in names:
                names.append(col["name"])

    # Papers the user gave a problem grade stay out of browsing and search by default;
    # tools that take an explicit paper id still read them, with the verdict attached.
    flagged = flagged_paper_ids(db) if exclude_flagged else set()
    papers: dict[str, dict[str, Any]] = {}
    if table_exists(db, "papers"):
        for row in db.execute("SELECT id, payload FROM papers"):
            if row["id"] in flagged:
                continue
            item = json.loads(row["payload"])
            papers[row["id"]] = item

    return papers, org, col_by_id, paper_col_names, paper_col_ids
