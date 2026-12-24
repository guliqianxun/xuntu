"""Read saved reading records without refreshing sources or initializing storage.

This is a portable reading view, not a restore package. The graph is copied as
stored: a later annotation edit must never replace a note's fixed excerpt.
"""

import filecmp
import hashlib
import json
import re
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import HTTPException
from pydantic import ValidationError

from xuntu.core import paper_records
from xuntu.core.locale import tr
from xuntu.core.paper_types import PaperRecord
from xuntu.knowledge import note_graph
from xuntu.knowledge.knowledge_types import MergeProposal, Note, NoteLink, Revision
from xuntu.parsing.web_snapshot import WebSnapshotError, load_verified_web_snapshot
from xuntu.reader import pdf_annotations
from xuntu.reader.annotations import LOCK
from xuntu.reader.pdf_positions import validated_position_pages

EXCLUSIONS = [
    "pdf_bytes",
    "unsaved_browser_drafts",
    "annotation_history_files",
    "research_objects",
    "temporary_candidate_overlays",
]


def _path(root: Path, relative: str) -> Path:
    path = root
    for part in Path(relative).parts:
        path /= part
        if path.is_symlink():
            raise ValueError("Linked reading storage is not supported")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Reading storage escaped its paper directory")
    return path


def _file_state(paths: list[Path]) -> list[tuple | None]:
    """How each file is now. An empty one is as good as none: it holds nothing."""
    result = []
    for path in paths:
        if path.is_symlink():
            raise ValueError("Linked SQLite sidecar is not supported")
        try:
            stat = path.stat()
            result.append(
                (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                if stat.st_size
                else None
            )
        except FileNotFoundError:
            result.append(None)
    return result


def _read_rows(path: Path, statement: str, parameters: tuple = ()) -> list:
    return _read(path, lambda database: database.execute(statement, parameters).fetchall())


def _read[T](path: Path, query: Callable[[sqlite3.Connection], T]) -> T:
    with path.open("rb") as file:
        header = file.read(100)
    if len(header) != 100 or header[:16] != b"SQLite format 3\0":
        raise ValueError("Invalid saved knowledge database")
    # Not the -shm: it only indexes the -wal. Any connection makes it, and an empty -wal, on
    # opening, and the last one to close takes both away, without a word of the library changed.
    sidecars = [path, *(Path(str(path) + suffix) for suffix in ("-wal", "-journal"))]
    if Path(str(path) + "-shm").is_symlink():
        raise ValueError("Linked SQLite sidecar is not supported")
    before = _file_state(sidecars)
    if header[18:20] == b"\x02\x02":
        # SQLite's read-only WAL connections may still update shared-memory read
        # marks. Read a stable copy instead; all SQLite side effects stay in /tmp.
        with TemporaryDirectory(prefix="xuntu-reading-export-") as temporary:
            copied = Path(temporary) / path.name
            copies = [(path, copied)]
            if before[1] is not None:
                copies.append((sidecars[1], Path(str(copied) + "-wal")))
            for source, copy in copies:
                shutil.copyfile(source, copy)
            # Times alone miss a write within one tick of the clock. Files that still read as they
            # were copied, after the last copy was made, all had this content at one moment.
            if _file_state(sidecars) != before or not all(
                filecmp.cmp(source, copy, shallow=False) for source, copy in copies
            ):
                raise ValueError("Reading storage changed during export; retry")
            found = _query(copied, query)
    elif header[18:20] == b"\x01\x01":
        # Unlike immutable mode, a real read transaction respects concurrent
        # note_graph commits in the default rollback-journal database.
        found = _query(path, query)
    else:
        raise ValueError("Unsupported SQLite journal format")
    return found


def _query[T](path: Path, query: Callable[[sqlite3.Connection], T]) -> T:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as database:
        database.execute("PRAGMA trusted_schema=OFF")
        database.execute("PRAGMA query_only=ON")
        database.execute("BEGIN")
        return query(database)


def _read_graph(path: Path) -> dict:
    if not path.exists():
        return note_graph.empty()
    rows = _read_rows(path, "SELECT id, payload FROM graph")
    if len(rows) > 1 or (rows and rows[0][0] != 1):
        raise ValueError("Invalid saved knowledge row")
    state = json.loads(rows[0][1]) if rows else note_graph.empty()
    return state


def _check_graph(state: dict, source_sha256: str, page_count: int) -> None:
    """Check readable contracts without normalizing or repairing the saved graph."""
    if not isinstance(state, dict) or type(state.get("version")) is not int or state["version"] < 0:
        raise ValueError("Invalid knowledge version")
    if state.get("source_sha256", source_sha256) != source_sha256:
        raise ValueError("Knowledge PDF identity mismatch")
    for name, model in (
        ("notes", Note),
        ("links", NoteLink),
        ("revisions", Revision),
    ):
        records = state.get(name)
        if not isinstance(records, dict):
            raise ValueError("Invalid knowledge collection")
        for ident, record in records.items():
            parsed = model.model_validate(record)
            if ident != parsed.id:
                raise ValueError("Knowledge record identity mismatch")
    if not isinstance(state.get("merges"), dict):
        raise ValueError("Invalid merge collection")
    for ident, envelope in state["merges"].items():
        if not isinstance(envelope, dict) or type(envelope.get("base_version")) is not int:
            raise ValueError("Invalid merge envelope")
        if envelope["base_version"] < 0:
            raise ValueError("Invalid merge base version")
        for key in ("request", "proposal"):
            if MergeProposal.model_validate(envelope[key]).id != ident:
                raise ValueError("Merge identity mismatch")
    if not isinstance(state.get("anchors"), dict) or not isinstance(state.get("sources"), list):
        raise ValueError("Invalid fixed knowledge sources")
    for anchor in state["anchors"].values():
        if (
            not isinstance(anchor, dict)
            or anchor.get("source_sha256", source_sha256) != source_sha256
        ):
            raise ValueError("Fixed excerpt PDF identity mismatch")
        validated_position_pages(anchor.get("position"), page_count)
        if not isinstance(anchor.get("text", ""), str) or not isinstance(
            anchor.get("comment", ""), str
        ):
            raise ValueError("Invalid fixed excerpt text")
    for source in state["sources"]:
        if not isinstance(source, dict) or not isinstance(source.get("id"), str):
            raise ValueError("Invalid saved text source")
    # JSON responses must not silently emit nonstandard NaN/Infinity values.
    json.dumps(state, allow_nan=False)


def _load_saved_reading_guide(
    catalog: Path, ident: str, digest: str, page_count: int
) -> dict | None:
    has_overviews = _read_rows(
        catalog,
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='material_overviews'",
    )
    if not has_overviews:
        return None
    guide_rows = _read_rows(
        catalog,
        "SELECT source_sha256, version, guide_json, updated_at FROM material_overviews WHERE material_id=?",
        (ident,),
    )
    if not guide_rows:
        return None
    from xuntu.knowledge.workbench_store import validate_reading_guide

    g_sha, g_ver, g_raw, g_updated = guide_rows[0]
    if g_sha != digest:
        raise ValueError("Reading guide source identity mismatch")
    parsed_guide = json.loads(g_raw)
    validate_reading_guide(parsed_guide, source_sha256=digest, page_count=page_count)
    return {
        "version": int(g_ver),
        "updated_at": float(g_updated),
        "guide": parsed_guide,
    }


def _web_reading_snapshot(data_root: Path, catalog: Path, ident: str, paper: PaperRecord) -> dict:
    from xuntu.knowledge.workbench_store import snapshot_id_for

    digest = paper.get("sha256") or ""
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or paper.get("title") is None:
        raise ValueError("Invalid web paper identity")

    snap_file = _path(_path(data_root.resolve(), ident), "web_snapshot.json")
    available = snap_file.is_file()
    if available:
        load_verified_web_snapshot(data_root.resolve(), paper)
    elif snap_file.exists():
        raise ValueError("Web snapshot is not a regular file")

    snap_id = snapshot_id_for(ident, digest)
    has_hl = _read_rows(
        catalog,
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='highlights'",
    )
    has_layouts = _read_rows(
        catalog,
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='canvas_layouts'",
    )
    annotations_out: list[dict] = []
    if has_hl:
        hl_rows = _read_rows(
            catalog,
            """
            SELECT id, color, quote, comment, locator_json
            FROM highlights
            WHERE snapshot_id = ? AND mark_type = 'web_highlight'
            ORDER BY sort_index ASC, updated_at ASC, id ASC
            """,
            (snap_id,),
        )
        for row in hl_rows:
            locator = json.loads(row[4])
            annotations_out.append(
                {
                    "id": row[0],
                    "type": "highlight",
                    "color": row[1],
                    "text": row[2],
                    "comment": row[3],
                    "webAnchor": locator,
                }
            )
    revision = 0
    if has_layouts:
        ver_rows = _read_rows(
            catalog,
            "SELECT version FROM canvas_layouts WHERE scope_key = ?",
            (f"web-highlights:{snap_id}",),
        )
        if ver_rows:
            revision = int(ver_rows[0][0])

    graph = note_graph.empty()
    saved_guide = _load_saved_reading_guide(catalog, ident, digest, 1)
    packet = {
        "schema": "xuntu-reading-export@1",
        "scope": "current_annotations_and_saved_note_graph",
        "not_a_backup": True,
        "excluded": EXCLUSIONS.copy(),
        "pdf": {
            "paper_id": ident,
            "title": paper["title"],
            "source_sha256": digest,
            "page_count": 1,
            "media_kind": "web",
            "origin_url": paper.get("origin_url") or paper.get("source_url"),
            "availability": "available" if available else "missing",
            "identity_verified": available,
        },
        "annotations": {
            "document_view": "web_highlights_v1",
            "document": {
                "version": "web-1.0",
                "configuration": {"annotators": []},
                "annotations": annotations_out,
                "entities": [],
            },
            "revision": revision,
            "stored_document": None,
        },
        "graph": graph,
        "sample_health": note_graph.sample_health(graph),
    }
    if saved_guide is not None:
        packet["reading_guide"] = saved_guide
    return packet


def reading_snapshot(data_root: Path, ident: str) -> dict:
    """Capture annotations and the saved graph while annotation writes are locked.

    The SQLite read transaction fixes the graph row while LOCK fixes the annotation
    file. Never acquire a SQLite write lock here: a note writer may already hold
    one while waiting for LOCK to pin an annotation.
    """
    try:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", ident):
            raise HTTPException(404, "论文不存在")
        with LOCK:
            catalog = _path(data_root.resolve(), "xuntu.sqlite3")
            if not catalog.exists():
                raise HTTPException(404, "论文库不存在")
            here, paper = _read(
                catalog,
                lambda database: (
                    database.execute("SELECT 1 FROM papers WHERE id=?", (ident,)).fetchone(),
                    paper_records.load(database, ident),
                ),
            )
            if here is None:
                raise HTTPException(404, "论文不存在")
            if paper is None:
                raise ValueError("Invalid saved paper record")
            if paper.get("media_kind") == "web":
                return _web_reading_snapshot(data_root, catalog, ident, paper)
            digest = paper.get("sha256") or ""
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("Invalid paper identity")
            pages = paper.get("pdf_info", {}).get("pages")
            if not isinstance(pages, list) or not pages or paper.get("title") is None:
                raise ValueError("Invalid saved PDF metadata")
            directory = _path(data_root.resolve(), ident)
            pdf = _path(directory, "source.pdf")
            available = pdf.is_file()
            if available:
                with pdf.open("rb") as file:
                    if hashlib.file_digest(file, "sha256").hexdigest() != digest:
                        raise ValueError("PDF identity mismatch")
            elif pdf.exists():
                raise ValueError("PDF source is not a regular file")
            _path(directory, "data/pdf_annotations.json")
            info = {"pdf_sha256": digest, "pdf_page_count": len(pages), "title": paper["title"]}
            document, revision, raw = pdf_annotations.read(directory, info)
            pdf_annotations.check(pdf_annotations.Document.model_validate(document), info)
            graph = _read_graph(_path(directory, "data/knowledge.sqlite3"))
            _check_graph(graph, digest, len(pages))
            saved_guide = _load_saved_reading_guide(catalog, ident, digest, len(pages))
            packet = {
                "schema": "xuntu-reading-export@1",
                "scope": "current_annotations_and_saved_note_graph",
                "not_a_backup": True,
                "excluded": EXCLUSIONS.copy(),
                "pdf": {
                    "paper_id": ident,
                    "title": paper["title"],
                    "source_sha256": digest,
                    "page_count": len(pages),
                    "availability": "available" if available else "missing",
                    "identity_verified": available,
                },
                "annotations": {
                    "document_view": "reader_api_view_with_legacy_defaults",
                    "document": document,
                    "revision": revision,
                    # Legacy pdf-1.0 is upgraded only in the API view. Keep its
                    # original JSON value as well, without rewriting the file.
                    "stored_document": json.loads(raw) if raw else None,
                },
                "graph": graph,
                "sample_health": note_graph.sample_health(graph),
            }
            if saved_guide is not None:
                packet["reading_guide"] = saved_guide
            return packet
    except HTTPException:
        raise
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        sqlite3.Error,
        ValidationError,
        WebSnapshotError,
    ) as error:
        raise HTTPException(
            409, "无法读取一致的阅读记录；请核对 PDF 身份及已保存的标注、笔记文件后重试"
        ) from error


def _text(value: str) -> str:
    """Fence untrusted text so headings, links, HTML and fences remain literal."""
    runs = re.findall(r"`+", value)
    fence = "`" * max(3, 1 + max((len(run) for run in runs), default=0))
    return f"{fence}text\n{value}\n{fence}\n"


def _record(value: object) -> str:
    return _text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))


def _pages(annotation: dict, page_count: int) -> str:
    pages = validated_position_pages(annotation["position"], page_count)
    first, last = pages[0]["pageIndex"] + 1, pages[-1]["pageIndex"] + 1
    return str(first) if first == last else f"{first}–{last}"


def _attribution(annotation: dict, document: dict) -> dict:
    entities = [
        entity
        for entity in document.get("entities", [])
        if entity["annotation_id"] == annotation["id"]
    ]
    owner = (
        annotation.get("xuntu_annotator_id")
        if annotation.get("type") == "image"
        else (entities[0].get("annotator_id") if len(entities) == 1 else None)
    )
    annotators = [
        item
        for item in document.get("configuration", {}).get("annotators", [])
        if item["id"] == owner
    ]
    return {
        "annotator": annotators[0] if owner and len(annotators) == 1 else {"kind": "unknown"},
        "saved_entity_declarations": entities,
    }


def _excerpt(annotation: dict, page_count: int) -> list[str]:
    if "webAnchor" in annotation and "position" not in annotation:
        anchor = annotation["webAnchor"]
        line_note = ""
        if isinstance(anchor.get("lineRange"), list) and len(anchor["lineRange"]) == 2:
            line_note = tr("（代码行 L{0}–{1}）", anchor["lineRange"][0], anchor["lineRange"][1])
        parts = [
            tr(
                "段落块：{0}，字符区间 {1}–{2}{3}。",
                anchor["blockId"],
                anchor["start"],
                anchor["end"],
                line_note,
            ),
            _record({"type": annotation.get("type"), "webAnchor": anchor}),
        ]
        if annotation.get("text"):
            parts.extend([tr("保存的原文摘录（网页不可变快照）："), _text(annotation["text"])])
        if annotation.get("comment"):
            parts.extend([tr("批注 / 解释（保存文本，非原文）："), _text(annotation["comment"])])
        return parts

    parts = [
        tr("页码：{0}。", _pages(annotation, page_count)),
        tr(
            "保存的位置（原始 position；pageIndex 从 0 开始，坐标保留 PDF 页面坐标，不转换为屏幕像素。区域及手写仅保留几何数据，不在 Markdown 中渲染）："
        ),
        _record({"type": annotation.get("type"), "position": annotation["position"]}),
    ]
    if "xuntu_text_source" in annotation:
        parts.append(
            tr(
                "机器解析文字：未核验；按完整文字片段框定位，不代表逐字字形定位。人工操作者或来源校验不等于识别、科学内容已核验。"
            )
        )
    elif annotation.get("type") in ("highlight", "underline"):
        parts.append(tr("保存的原文摘录（保留保存时文本；本导出不重新校对原 PDF）："))
    else:
        if annotation.get("type") == "image":
            parts.append(tr("原文区域：区域框本身不含文字摘录。"))
        if annotation.get("text"):
            parts.append(tr("标注内容 / 解释（非原文摘录）："))
    if annotation.get("text"):
        parts.append(_text(annotation["text"]))
    if annotation.get("comment"):
        parts.extend([tr("批注 / 解释（保存文本，非原文）："), _text(annotation["comment"])])
    return parts


def _citations(citations: list[dict], sources: list[dict]) -> list[str]:
    parts = []
    for citation in citations:
        source = next((item for item in sources if item["id"] == citation["block_id"]), None)
        parts.extend(
            [
                tr("保存的引用摘录："),
                _text(citation["quote"]),
                _record(
                    {
                        **citation,
                        "saved_source_page": source.get("page") if source else None,
                        "source_available_in_graph": source is not None,
                    }
                ),
            ]
        )
    return parts


def reading_markdown(snapshot: dict) -> str:
    """Render only the captured packet; no source rereads or network lookups."""
    pdf, annotations, graph = snapshot["pdf"], snapshot["annotations"], snapshot["graph"]
    samples = snapshot.get("sample_health")
    if samples is None:
        samples = note_graph.sample_health(graph)
    document = annotations["document"]
    stored_document = annotations["stored_document"] or {}
    parts = [
        tr("# 已保存的阅读记录"),
        _text(pdf["title"]),
        tr(
            "这是可读导出，不是完整备份。不含 PDF 原件、浏览器未保存草稿、标注历史文件、科研对象及临时候选试读。Markdown 展示当前记录及固定出处，不含全部笔记修订正文；完整已保存笔记图及修订请使用 JSON 导出。"
        ),
        tr(
            "标注、笔记和关系的状态及作者均为保存的声明，不认证人工身份，不代表科学核验通过。排除、归档、拒绝或过期记录保留其状态，不作为有效证据推荐。"
        ),
        _record(
            {
                **pdf,
                "annotation_revision": annotations["revision"],
                "knowledge_version": graph["version"],
            }
        ),
    ]
    if not pdf["identity_verified"]:
        parts.append(tr("原 PDF 缺失：仅使用已保存的 PDF 身份，未核验原件，当前不能定位原文。"))
    parts.append(tr("## 当前标注"))
    if not document["annotations"]:
        parts.append(tr("尚无已保存标注。"))
    for number, annotation in enumerate(document["annotations"], start=1):
        parts.extend(
            [
                tr("### 标注 {0}", number),
                _record(
                    {
                        "id": annotation["id"],
                        "type": annotation["type"],
                        "hidden": annotation.get("_hidden", False),
                        **_attribution(annotation, stored_document),
                    }
                ),
                *_excerpt(annotation, pdf["page_count"]),
            ]
        )
    anchors = {ident: index for index, ident in enumerate(graph["anchors"], start=1)}
    parts.append(tr("## 个人笔记 / 解释"))
    if not graph["notes"]:
        parts.append(tr("尚无已保存笔记。"))
    for number, note in enumerate(graph["notes"].values(), start=1):
        revision = graph["revisions"].get(note["revision_id"])
        parts.extend(
            [
                tr("### 笔记 {0}", number),
                _record(
                    {
                        "id": note["id"],
                        "revision": note["revision_id"],
                        "kind": note["kind"],
                        "argument_roles": note.get("argument_roles", []),
                        "status": note.get("status", "draft"),
                        "sample": note.get("sample"),
                        "sample_health": samples.get(note["id"]),
                        "actor": revision.get("actor") if revision else {"kind": "unknown"},
                        "fixed_excerpts": [
                            {
                                "id": ident,
                                "number": anchors.get(ident),
                                "available": ident in anchors,
                            }
                            for ident in note.get("anchor_ids", [])
                        ],
                    }
                ),
                _text(note["body"]),
            ]
        )
        if note.get("sample"):
            health = samples[note["id"]]
            parts.append(
                tr("人工打样记录：人工确认只表示此记录已由读者核对，不认证其科学真值。")
                + (
                    tr(
                        "来源或名词依赖已变化或尚未确认，原确认状态不再代表当前可用样例；需重新核对。"
                    )
                    if health["stale"]
                    else ""
                )
            )
        for qualifier in note.get("qualifiers", []):
            parts.extend(
                [
                    tr("独立条件 / 限定（值、缺失或推断状态及原因均按保存记录）："),
                    _record({key: value for key, value in qualifier.items() if key != "evidence"}),
                    *_citations(qualifier.get("evidence", []), graph["sources"]),
                ]
            )
        parts.extend(_citations(note.get("citations", []), graph["sources"]))
    parts.append(tr("## 笔记关系（固定端点版本）"))
    if not graph["links"]:
        parts.append(tr("尚无已保存关系。"))
    for number, link in enumerate(graph["links"].values(), start=1):
        parts.extend(
            [
                tr("### 关系 {0}", number),
                tr("解释及端点版本按保存记录显示；过期关系不重新绑定当前笔记。"),
                _record(link),
            ]
        )
    if "reading_guide" in snapshot:
        guide_envelope = snapshot["reading_guide"]
        guide = guide_envelope["guide"]
        parts.extend(
            [
                tr("## 研读框架"),
                _record(
                    {
                        "version": guide_envelope["version"],
                        "updated_at": guide_envelope["updated_at"],
                        "example": guide.get("example", False),
                        "framework": guide.get("framework"),
                    }
                ),
            ]
        )
        for index, claim in enumerate(guide.get("claims", []), start=1):
            parts.extend(
                [
                    tr("### 论点 {0}", index),
                    _record(
                        {
                            "id": claim["id"],
                            "title": claim["title"],
                            "source_page": claim["source"]["page"],
                            "relation_count": len(claim.get("relations", [])),
                        }
                    ),
                    _text(claim.get("statement") or tr("尚未记录")),
                ]
            )
        if guide.get("inbox"):
            parts.append(tr("### 笔记"))
            for item in guide["inbox"]:
                parts.append(
                    _record(
                        {
                            "id": item["id"],
                            "kind": item["kind"],
                            "attribution": item["attribution"],
                            "title": item["title"],
                            "body": item["body"],
                            **(
                                {"source_page": item["source"]["page"]}
                                if isinstance(item.get("source"), dict)
                                else {}
                            ),
                        }
                    )
                )
        if guide.get("recall"):
            parts.extend([tr("### 综合判断"), _text(guide["recall"])])
    parts.append(tr("## 固定历史出处"))
    parts.append(
        tr(
            "以下摘录来自笔记图保存的独立快照。当前标注被修改、删除或排除时，此处仍保留旧文本和旧位置；不使用当前同名标注替换。历史快照未必保存完整的操作者归属，不能据当前标注员配置补认作者。"
        )
    )
    if not anchors:
        parts.append(tr("尚无固定摘录。"))
    for ident, number in anchors.items():
        anchor = graph["anchors"][ident]
        parts.extend(
            [
                tr("### 固定摘录 {0}", number),
                _record(
                    {
                        "id": ident,
                        "native_annotation_id": anchor.get("native_annotation_id"),
                        "source_sha256": anchor.get("source_sha256"),
                        "saved_annotator_id": anchor.get("xuntu_annotator_id"),
                        "attribution": "unknown",
                    }
                ),
                *_excerpt(anchor, pdf["page_count"]),
            ]
        )
    parts.extend(
        [
            tr("## 版本范围"),
            _record(
                {
                    "saved_revisions": len(graph["revisions"]),
                    "saved_merge_records": len(graph["merges"]),
                    "saved_text_sources": len(graph["sources"]),
                    "full_history": tr(
                        "保留于 JSON 导出的 graph；本 Markdown 不展开全部历史正文。"
                    ),
                }
            ),
        ]
    )
    return "\n\n".join(parts) + "\n"
