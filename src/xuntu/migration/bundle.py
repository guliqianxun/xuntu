"""Writing an xuntu-backup@1 bundle, and merging one back into this library.

A bundle is a ZIP: manifest.json, db/tables.json (every domain's rows), the files kept beside each
paper, and, by scope, the PDFs and web page assets. An import checks every entry before it
writes anything, lands files before rows so a paper is readable the moment it appears, merges all
rows in one transaction, and only then remembers the exchange.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import platform
import sqlite3
import tempfile
import time
import uuid
import zipfile
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

from pypdf.errors import PdfReadError

from xuntu.core import paper_records
from xuntu.core.ai_provider import services_needing_key
from xuntu.core.settings import RuntimeSettings, SettingsChange, SettingsStore
from xuntu.library import custom_fields as cf
from xuntu.library.paper_store import MAX_PDF_BYTES, source_pdf_path
from xuntu.migration.common import (
    BACKUP_SCHEMA,
    MAX_ARCHIVE_ENTRIES,
    MAX_IMPORT_ARCHIVE_BYTES,
    MAX_METADATA_ENTRY_BYTES,
    MAX_UNCOMPRESSED_TOTAL_BYTES,
    PAPER_ID_RE,
    PORTABLE_SETTINGS_KEYS,
    SAFE_ASSET_RE,
    SUMMARY_KEYS,
    ExportScope,
    Merge,
    MigrationError,
    atomic_write_bytes,
    read_zip_member_bytes,
    read_zip_member_to_file,
    safe_regular_file,
    sha256_file,
    table_exists,
    unlink_quietly,
    validate_archive_entry,
)
from xuntu.migration.domains.papers import sanitize_exported_paper
from xuntu.migration.paper_files import (
    backup_sqlite_bytes,
    iter_lightweight_paper_files,
    knowledge_graph_state,
    merge_pdf_annotations_json,
)
from xuntu.migration.registry import collect_tables, ensure_tables, merge_tables
from xuntu.migration_sync import (
    Base,
    Conflict,
    both_changed,
    conflicts_dir,
    describe_side,
    files_held_elsewhere,
    last_exchange,
    record_received,
    select_papers,
)
from xuntu.parsing.document import inspect_pdf
from xuntu.parsing.web_snapshot import MAX_IMAGE_BYTES


def _papers_with_files(root: Path, papers: Mapping[str, Mapping[str, Any]]) -> set[str]:
    return {
        pid
        for pid, paper in papers.items()
        if paper.get("media_kind") == "web" or safe_regular_file(root / pid / "source.pdf")
    }


def build_export_archive(
    *,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    settings: SettingsStore,
    app_version: str,
    scope: ExportScope = "metadata",
    include_parse_artifacts: bool = True,
    include_agent: bool = True,
    include_settings: bool = True,
    collection_ids: set[str] | None = None,
    unfiled: bool = False,
    skip_held_files: bool = False,
    only_paper_ids: set[str] | None = None,
    with_pdfs: bool = True,
) -> tuple[Path, str, dict[str, Any]]:
    """Build a portable POSIX ZIP archive under the chosen split/full scope.

    With `collection_ids` or `unfiled`, only those papers (see `select_papers`), narrowed further
    to `only_paper_ids` if given. With `skip_held_files`, without the PDFs the other side was last
    seen to have; without `with_pdfs`, without any PDF (web page assets still come).
    """
    root = data_root.resolve()
    partial = bool(collection_ids) or unfiled
    now = dt.datetime.now(dt.UTC)
    stamp = now.astimezone().strftime("%Y%m%d-%H%M%S")
    download_name = f"xuntu-{'partial' if partial else scope}-{stamp}.zip"

    handle = tempfile.NamedTemporaryFile(prefix="xuntu-export-", suffix=".zip", delete=False)
    zip_path = Path(handle.name)
    handle.close()

    manifest_files: list[dict[str, Any]] = []
    warnings: list[str] = []
    stats: dict[str, int] = {
        "papers": 0,
        "collections": 0,
        "highlights": 0,
        "guides": 0,
        "agent_sessions": 0,
        "pdfs": 0,
        "web_assets": 0,
        "paper_artifacts": 0,
    }

    try:
        with closing(connect()) as db:
            paper_ids = (
                select_papers(db, collection_ids or set(), unfiled=unfiled) if partial else None
            )
            if paper_ids is not None and only_paper_ids is not None:
                paper_ids &= only_paper_ids
            if paper_ids is not None and not paper_ids:
                raise MigrationError("所选分类里没有文献", 422)
            papers_meta = [
                (pid, sanitize_exported_paper(paper))
                for pid, paper in sorted(paper_records.load_all(db).items())
                if PAPER_ID_RE.fullmatch(pid) and (paper_ids is None or pid in paper_ids)
            ]
            stats["papers"] = len(papers_meta)
            tables_payload = (
                collect_tables(
                    db,
                    include_agent=include_agent,
                    paper_ids=paper_ids,
                    collection_ids=collection_ids,
                )
                if scope in ("metadata", "full")
                else None
            )
            if tables_payload is not None:
                papers_by_id = dict(papers_meta)
                tables_payload.update(
                    describe_side(db, set(papers_by_id), _papers_with_files(root, papers_by_id))
                )
            held_elsewhere = files_held_elsewhere(db) if skip_held_files else set()

        with zipfile.ZipFile(
            zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as zf:
            if tables_payload is not None:
                stats["collections"] = len(tables_payload["collections"])
                stats["highlights"] = len(tables_payload["highlights"])
                stats["guides"] = len(tables_payload["material_overviews"])
                stats["agent_sessions"] = len(tables_payload.get("agent_sessions", []))

                tables_bytes = json.dumps(
                    tables_payload, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
                zf.writestr("db/tables.json", tables_bytes)
                manifest_files.append(
                    {
                        "path": "db/tables.json",
                        "kind": "db_tables",
                        "sha256": hashlib.sha256(tables_bytes).hexdigest(),
                        "bytes": len(tables_bytes),
                    }
                )

                if include_settings:
                    values = settings.read()["values"]
                    portable = {key: values[key] for key in PORTABLE_SETTINGS_KEYS if key in values}
                    settings_bytes = json.dumps(portable, ensure_ascii=False, indent=2).encode(
                        "utf-8"
                    )
                    zf.writestr("db/portable_settings.json", settings_bytes)
                    manifest_files.append(
                        {
                            "path": "db/portable_settings.json",
                            "kind": "portable_settings",
                            "sha256": hashlib.sha256(settings_bytes).hexdigest(),
                            "bytes": len(settings_bytes),
                        }
                    )

                for pid, _ in papers_meta:
                    paper_dir = root / pid
                    for disk_path, zip_rel, kind in iter_lightweight_paper_files(
                        paper_dir, pid, include_parse_artifacts=include_parse_artifacts
                    ):
                        raw = (
                            backup_sqlite_bytes(disk_path)
                            if kind == "legacy_knowledge"
                            else disk_path.read_bytes()
                        )
                        zf.writestr(zip_rel, raw)
                        manifest_files.append(
                            {
                                "path": zip_rel,
                                "paper_id": pid,
                                "kind": kind,
                                "sha256": hashlib.sha256(raw).hexdigest(),
                                "bytes": len(raw),
                            }
                        )
                        stats["paper_artifacts"] += 1

            if scope in ("files", "full"):
                for pid, paper in papers_meta:
                    if pid in held_elsewhere:
                        continue
                    paper_dir = root / pid
                    media_kind = paper.get("media_kind", "pdf")
                    if media_kind != "web" and with_pdfs:
                        src_pdf = paper_dir / "source.pdf"
                        if src_pdf.exists() or src_pdf.is_symlink():
                            if not safe_regular_file(src_pdf, max_bytes=MAX_PDF_BYTES):
                                warnings.append(
                                    f"已跳过异常或超限 PDF 源文件：{paper.get('title', pid)}"
                                )
                            else:
                                digest = sha256_file(src_pdf)
                                if digest != paper.get("sha256") or digest[:24] != pid:
                                    warnings.append(
                                        f"PDF SHA-256 校验不一致，已跳过以免污染迁移包：{paper.get('title', pid)}"
                                    )
                                else:
                                    zip_rel = f"files/{pid}/source.pdf"
                                    zf.write(
                                        src_pdf, arcname=zip_rel, compress_type=zipfile.ZIP_STORED
                                    )
                                    size = src_pdf.stat().st_size
                                    manifest_files.append(
                                        {
                                            "path": zip_rel,
                                            "paper_id": pid,
                                            "kind": "pdf",
                                            "sha256": digest,
                                            "bytes": size,
                                            "filename": paper.get("filename") or f"{pid}.pdf",
                                            "title": paper.get("title") or pid,
                                        }
                                    )
                                    stats["pdfs"] += 1
                    assets_dir = paper_dir / "assets"
                    if not assets_dir.is_dir() or assets_dir.is_symlink():
                        continue
                    for asset in sorted(assets_dir.iterdir()):
                        if not SAFE_ASSET_RE.fullmatch(asset.name) or not safe_regular_file(
                            asset, max_bytes=MAX_IMAGE_BYTES
                        ):
                            continue
                        digest = sha256_file(asset)
                        zip_rel = f"files/{pid}/assets/{asset.name}"
                        zf.write(asset, arcname=zip_rel, compress_type=zipfile.ZIP_STORED)
                        manifest_files.append(
                            {
                                "path": zip_rel,
                                "paper_id": pid,
                                "kind": "web_asset",
                                "sha256": digest,
                                "bytes": asset.stat().st_size,
                            }
                        )
                        stats["web_assets"] += 1

            manifest: dict[str, Any] = {
                "schema": BACKUP_SCHEMA,
                "scope": scope,
                "created_at": now.timestamp(),
                "created_at_iso": now.isoformat(),
                "app_version": app_version,
                "platform": platform.system().lower(),
                "includes": {
                    "metadata": scope in ("metadata", "full"),
                    "files": scope in ("files", "full"),
                    "parse_artifacts": include_parse_artifacts and scope in ("metadata", "full"),
                    "agent": include_agent and scope in ("metadata", "full"),
                    "settings": include_settings and scope in ("metadata", "full"),
                },
                "stats": stats,
                "files": manifest_files,
                "warnings": warnings,
            }
            zf.writestr(
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            )
        if partial and zip_path.stat().st_size > MAX_IMPORT_ARCHIVE_BYTES:
            raise MigrationError("所选内容超过 2 GB，另一台机器收不下，请少选几个分类", 413)
        return zip_path, download_name, manifest
    except Exception:
        unlink_quietly(zip_path)
        raise


def _import_settings(settings: SettingsStore, raw: bytes) -> tuple[bool, dict[str, Any] | None]:
    """Merge the portable settings: (applied, what is left for the reader to decide).

    Settings that would leave a model without the key it has now are not applied. They come back
    whole, with the services that need a key, to be shown and then saved like any other settings.
    """
    imported = json.loads(raw)
    if not isinstance(imported, dict):
        return False, None
    current = settings.read()
    portable = {key: imported[key] for key in PORTABLE_SETTINGS_KEYS if key in imported}
    merged = RuntimeSettings.model_validate({**current["values"], **portable})
    already = services_needing_key(current["values"])
    values = merged.model_dump()
    needs_key = [item for item in services_needing_key(values) if item not in already]
    if needs_key:
        return False, {"version": current["version"], "values": values, "needs_key": needs_key}
    settings.save(SettingsChange(version=current["version"], values=merged))
    return True, None


def import_archive(
    *,
    archive_path: Path,
    data_root: Path,
    connect: Callable[[], sqlite3.Connection],
    settings: SettingsStore,
    include_agent: bool = True,
    include_settings: bool = False,
) -> dict[str, Any]:
    """Safely validate and non-destructively merge a metadata, files, or full ZIP archive."""
    root = data_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    try:
        zf = zipfile.ZipFile(archive_path, "r")
    except zipfile.BadZipFile as exc:
        raise MigrationError("无效的 ZIP 迁移包", 422) from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            raise MigrationError("迁移包包含的条目数量超出限制", 413)
        declared_total = sum(max(0, int(info.file_size)) for info in infos)
        if declared_total > MAX_UNCOMPRESSED_TOTAL_BYTES:
            raise MigrationError("迁移包解压后总大小超出限制", 413)

        categorized: dict[str, list[tuple[zipfile.ZipInfo, str]]] = {
            "manifest": [],
            "db_tables": [],
            "portable_settings": [],
            "pdf": [],
            "web_asset": [],
            "mutable_artifact": [],
            "immutable_artifact": [],
        }
        seen_names: set[str] = set()
        for info in infos:
            rel_path, kind, _ = validate_archive_entry(info)
            if kind == "dir":
                continue
            if rel_path in seen_names:
                raise MigrationError(f"迁移包存在重复条目：{rel_path}", 422)
            seen_names.add(rel_path)
            categorized[kind].append((info, rel_path))

        if len(categorized["manifest"]) != 1:
            raise MigrationError("迁移包缺少有效的 manifest.json 清单", 422)

        manifest_info, _ = categorized["manifest"][0]
        try:
            manifest = json.loads(
                read_zip_member_bytes(zf, manifest_info, max_bytes=MAX_METADATA_ENTRY_BYTES)
            )
        except (ValueError, UnicodeDecodeError) as exc:
            raise MigrationError("manifest.json 内容损坏，无法解析", 422) from exc
        if (
            not isinstance(manifest, dict)
            or manifest.get("schema") != BACKUP_SCHEMA
            or manifest.get("scope") not in ("metadata", "files", "full")
        ):
            raise MigrationError("不支持的迁移包格式或版本", 422)

        manifest_files: dict[str, dict[str, Any]] = {}
        for item in manifest.get("files") or []:
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                manifest_files[item["path"]] = item

        pdfs_restored = 0
        pdfs_already_present = 0
        web_assets_restored = 0
        restored_pdf_ids: set[str] = set()

        # Phase A: Verify & extract binary PDFs and web assets BEFORE merging SQLite rows
        # so full/files-first imports immediately mark papers as readable.
        for info, rel_path in categorized["pdf"]:
            parts = rel_path.split("/")
            paper_id = parts[1]
            expected_meta = manifest_files.get(rel_path)
            tmp_pdf = root / f".mig-pdf-{uuid.uuid4().hex}.tmp"
            try:
                _, digest = read_zip_member_to_file(zf, info, tmp_pdf, max_bytes=MAX_PDF_BYTES)
                if digest[:24] != paper_id:
                    raise MigrationError(f"PDF 校验失败（内容指纹与目录不匹配）：{rel_path}", 422)
                if expected_meta and isinstance(expected_meta.get("sha256"), str):
                    if digest != expected_meta["sha256"]:
                        raise MigrationError(f"PDF SHA-256 校验失败：{rel_path}", 422)
                try:
                    inspect_pdf(tmp_pdf)
                except (ValueError, PdfReadError) as exc:
                    raise MigrationError(f"迁移包中的 PDF 文件已损坏：{rel_path}", 422) from exc

                dest = source_pdf_path(root, paper_id)
                if dest.exists() or dest.is_symlink():
                    if safe_regular_file(dest) and sha256_file(dest) == digest:
                        pdfs_already_present += 1
                    else:
                        warnings.append(f"本地已存在同名文献目录 {paper_id} 的源文件，未覆盖")
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp_pdf.replace(dest)
                    pdfs_restored += 1
                    restored_pdf_ids.add(paper_id)
            finally:
                unlink_quietly(tmp_pdf)

        for info, rel_path in categorized["web_asset"]:
            parts = rel_path.split("/")
            paper_id, asset_name = parts[1], parts[3]
            expected_meta = manifest_files.get(rel_path)
            raw = read_zip_member_bytes(zf, info, max_bytes=MAX_IMAGE_BYTES)
            digest = hashlib.sha256(raw).hexdigest()
            if expected_meta and isinstance(expected_meta.get("sha256"), str):
                if digest != expected_meta["sha256"]:
                    raise MigrationError(f"网页媒体资源校验失败：{rel_path}", 422)
            dest = (root / paper_id / "assets" / asset_name).resolve()
            if dest.parent != (root / paper_id / "assets").resolve():
                raise MigrationError(f"非法的资源目标路径：{rel_path}", 422)
            if not dest.exists() and not dest.is_symlink():
                atomic_write_bytes(dest, raw, root)
                web_assets_restored += 1

        # Phase B: Merge SQLite tables, or clear pdf_detached flags for pure `files` imports.
        merge_summary: dict[str, int] = dict.fromkeys(SUMMARY_KEYS, 0)
        newer_paper_ids: set[str] = set()
        updated_highlight_ids_by_paper: dict[str, set[str]] = {}
        newer_here_ids_by_paper: dict[str, set[str]] = {}
        tables: dict[str, Any] = {}
        bases: dict[str, Base] = {}
        conflicts: list[Conflict] = []
        rule_conflicts: list[dict[str, Any]] = []
        notes_versions: dict[str, int] = {}

        if categorized["db_tables"]:
            tables_info, _ = categorized["db_tables"][0]
            raw_tables = read_zip_member_bytes(zf, tables_info, max_bytes=MAX_METADATA_ENTRY_BYTES)
            expected_tables = manifest_files.get("db/tables.json")
            if expected_tables and isinstance(expected_tables.get("sha256"), str):
                if hashlib.sha256(raw_tables).hexdigest() != expected_tables["sha256"]:
                    raise MigrationError("db/tables.json SHA-256 校验失败", 422)
            try:
                tables = json.loads(raw_tables)
            except (ValueError, UnicodeDecodeError) as exc:
                raise MigrationError("db/tables.json 解析失败", 422) from exc
            if not isinstance(tables, dict) or not all(
                isinstance(rows, list) for rows in tables.values()
            ):
                raise MigrationError("db/tables.json 格式无效", 422)

            with closing(connect()) as db:
                ensure_tables(db)
                bases = last_exchange(db, tables)
                merge = Merge(
                    tables=tables,
                    data_root=root,
                    include_agent=include_agent,
                    warnings=warnings,
                    bases=bases,
                    conflicts=conflicts,
                    rule_conflicts=rule_conflicts,
                )
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("PRAGMA foreign_keys = ON")
                    merge_tables(db, merge)
                    merge_summary.update(merge.summary)
                newer_paper_ids = merge.newer_paper_ids
                updated_highlight_ids_by_paper = merge.updated_highlight_ids
                newer_here_ids_by_paper = merge.newer_here_highlight_ids
        elif restored_pdf_ids:
            with closing(connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if table_exists(db, "papers"):
                    for pid, paper in paper_records.load_all(db, restored_pdf_ids).items():
                        if (
                            paper.get("media_kind", "pdf") != "web"
                            and safe_regular_file(source_pdf_path(root, pid))
                            and paper.get("pdf_detached")
                        ):
                            paper.pop("pdf_detached", None)
                            paper["updated_at"] = time.time()
                            paper_records.save(db, paper)
                            merge_summary["papers_updated"] += 1

        # Phase C: Restore per-paper parse artifacts, annotations, revisions, and web snapshots.
        artifacts_restored = 0
        for kind in ("immutable_artifact", "mutable_artifact"):
            for info, rel_path in categorized[kind]:
                parts = rel_path.split("/")
                paper_id = parts[1]
                sub_parts = parts[2:]
                raw = read_zip_member_bytes(zf, info, max_bytes=MAX_METADATA_ENTRY_BYTES)
                expected_meta = manifest_files.get(rel_path)
                if expected_meta and isinstance(expected_meta.get("sha256"), str):
                    if hashlib.sha256(raw).hexdigest() != expected_meta["sha256"]:
                        raise MigrationError(f"元数据附件 SHA-256 校验失败：{rel_path}", 422)
                if sub_parts == ["data", "knowledge.sqlite3"]:
                    if not raw.startswith(b"SQLite format 3\x00"):
                        raise MigrationError(f"无效的 SQLite 知识库文件：{rel_path}", 422)
                paper_dir = (root / paper_id).resolve()
                if paper_dir.parent != root or paper_dir.name != paper_id:
                    raise MigrationError(f"非法论文目录：{rel_path}", 422)
                dest = (paper_dir / "/".join(sub_parts)).resolve()
                if not dest.is_relative_to(paper_dir):
                    raise MigrationError(f"非法目标路径：{rel_path}", 422)

                if sub_parts == ["data", "pdf_annotations.json"] and not dest.is_symlink():
                    if not dest.exists():
                        atomic_write_bytes(dest, raw, root)
                        artifacts_restored += 1
                    elif dest.is_file():
                        merged_ann = merge_pdf_annotations_json(
                            dest.read_bytes(),
                            raw,
                            updated_ids=updated_highlight_ids_by_paper.get(paper_id, set()),
                            newer_here_ids=newer_here_ids_by_paper.get(paper_id, set()),
                            prefer_incoming=paper_id in newer_paper_ids,
                        )
                        if merged_ann is not None:
                            atomic_write_bytes(dest, merged_ann, root)
                            artifacts_restored += 1
                    continue

                if sub_parts == ["data", "knowledge.sqlite3"] and not dest.is_symlink():
                    incoming_ver, incoming_notes = knowledge_graph_state(raw)
                    notes_versions[paper_id] = incoming_ver
                    if not dest.exists():
                        atomic_write_bytes(dest, raw, root)
                        artifacts_restored += 1
                    elif dest.is_file():
                        existing_ver, existing_notes = knowledge_graph_state(
                            backup_sqlite_bytes(dest)
                        )
                        theirs_newer = incoming_ver > existing_ver
                        base = bases.get(paper_id)
                        lost_ver, lost_notes = (
                            (existing_ver, existing_notes)
                            if theirs_newer
                            else (incoming_ver, incoming_notes)
                        )
                        if (
                            base is not None
                            and lost_ver > 0
                            and both_changed(base.notes_version, existing_ver, incoming_ver)
                            and existing_notes != incoming_notes
                        ):
                            conflicts.append(Conflict(paper_id, "notes", lost_ver, lost_notes))
                        if theirs_newer:
                            atomic_write_bytes(dest, raw, root)
                            artifacts_restored += 1
                    continue

                should_write = (
                    (not dest.exists() and not dest.is_symlink())
                    if kind == "immutable_artifact"
                    else (
                        not dest.exists()
                        and not dest.is_symlink()
                        or (paper_id in newer_paper_ids and not dest.is_symlink())
                    )
                )
                if should_write:
                    atomic_write_bytes(dest, raw, root)
                    artifacts_restored += 1

        for conflict in conflicts:
            atomic_write_bytes(
                conflicts_dir(root, conflict.paper_id)
                / f"conflict-{conflict.kind}-{conflict.stamp}.json",
                conflict.payload.encode("utf-8"),
                root,
            )
        # Last, so an import that failed half-way is not remembered as an exchange.
        if tables:
            with closing(connect()) as db, db:
                record_received(db, tables, notes_versions)

        # Phase D: Optional portable settings merge (never alters library_path or zotero_database).
        settings_applied = False
        settings_pending: dict[str, Any] | None = None
        if include_settings and categorized["portable_settings"]:
            settings_info, _ = categorized["portable_settings"][0]
            raw_settings = read_zip_member_bytes(
                zf, settings_info, max_bytes=MAX_METADATA_ENTRY_BYTES
            )
            try:
                settings_applied, settings_pending = _import_settings(settings, raw_settings)
            except Exception as exc:
                warnings.append(f"模型与解析配置未自动应用（可稍后在设置中手动调整）：{exc}")

        with closing(connect()) as db:
            rules_version = cf.current_version(db)  # 换成对方的 is checked against it
            missing_pdf_count = 0
            if table_exists(db, "papers"):
                for pid, paper in paper_records.load_all(db).items():
                    if paper.get("media_kind", "pdf") != "web" and not safe_regular_file(
                        root / pid / "source.pdf"
                    ):
                        missing_pdf_count += 1

        return {
            "schema": BACKUP_SCHEMA,
            "scope": manifest["scope"],
            **merge_summary,
            "pdfs_restored": pdfs_restored,
            "pdfs_already_present": pdfs_already_present,
            "web_assets_restored": web_assets_restored,
            "artifacts_restored": artifacts_restored,
            "settings_applied": settings_applied,
            "settings_pending": settings_pending,
            "missing_pdf_count": missing_pdf_count,
            "conflict_count": len(conflicts),
            "rule_conflicts": rule_conflicts,
            "rules_version": rules_version,
            "warnings": warnings,
        }
