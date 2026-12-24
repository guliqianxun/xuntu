"""The queue behind importing from the web: each job fetches a page, a PDF or a DOI in the background
and hands the result to `web_papers.py`.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_futures
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from xuntu.core import paper_records
from xuntu.core.limits import MAX_PDF_BYTES
from xuntu.core.paper_types import PublicPaper
from xuntu.library.paper_hierarchy import table_exists
from xuntu.library.paper_store import PaperImportError, PDFTooLarge
from xuntu.library.web_papers import (
    _assign_paper_to_collection,
    _find_paper_by_doi,
    _import_arxiv_pdf_bytes,
    _import_pdf_bytes_with_meta,
    _keep_in_tx,
    _patch_paper_metadata,
    _set_companion_status,
    _store_companion_web_snapshot,
    _store_doi_metadata_stub,
    _store_web_snapshot,
    keep_web_version,
)
from xuntu.parsing.arxiv_companion import canonical_arxiv_urls, extract_arxiv_id_from_url_or_text
from xuntu.parsing.doi_lookup import _resolve_doi_via_safe_fetch, parse_batch_import_line
from xuntu.parsing.web_import_worker import run_web_import_pipeline
from xuntu.parsing.web_snapshot import WebSnapshotError, fetch_safe_url, validate_public_url

logger = logging.getLogger(__name__)

_DEFAULT_FETCH_SAFE_URL = fetch_safe_url


class _JobCancelled(Exception):
    """Internal sentinel raised when a web import job is cancelled by the user."""


def _terminate_process(proc: subprocess.Popen[str], grace: float = 1.5) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        return
    try:
        proc.wait(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        proc.kill()
        proc.wait(timeout=2.0)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _default_worker_command(input_path: Path, output_path: Path) -> list[str]:
    if getattr(sys, "frozen", False):
        return [
            sys.executable,
            "--web-import-worker",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
        ]
    return [
        sys.executable,
        "-m",
        "xuntu.parsing.web_import_worker",
        "--input",
        str(input_path),
        "--output",
        str(output_path),
    ]


def _sync_rss_web_job(
    connect: Callable[[], sqlite3.Connection],
    job_id: str | None = None,
    *,
    data_root: Path | None = None,
    saved_paper_id: str | None = None,
    clear_all_stale: bool = False,
) -> None:
    """Keep rss_entries links consistent when async web import jobs finish, fail, cancel, or reset."""
    if saved_paper_id is None and data_root is not None:
        if not (data_root.resolve() / "xuntu.sqlite3").is_file():
            return
    try:
        with closing(connect()) as db, db:
            if not table_exists(db, "rss_entries"):
                return
            if clear_all_stale:
                db.execute(
                    "UPDATE rss_entries SET saved_web_job_id = NULL WHERE saved_web_job_id IS NOT NULL"
                )
            elif job_id and saved_paper_id:
                db.execute(
                    """
                    UPDATE rss_entries
                    SET saved_paper_id = ?, saved_web_job_id = NULL, curated_at = COALESCE(curated_at, ?)
                    WHERE saved_web_job_id = ?
                    """,
                    (saved_paper_id, time.time(), job_id),
                )
            elif job_id:
                db.execute(
                    "UPDATE rss_entries SET saved_web_job_id = NULL WHERE saved_web_job_id = ?",
                    (job_id,),
                )
    except sqlite3.Error:
        pass


def _clear_stale_companion_jobs(
    connect: Callable[[], sqlite3.Connection],
    *,
    data_root: Path,
) -> None:
    """Recover papers whose companion HTML sync was interrupted by a process restart, and those whose
    whole web version a failed refetch had closed before #104."""
    root = data_root.resolve()
    if not (root / "xuntu.sqlite3").is_file():
        return
    try:
        with closing(connect()) as db, db:
            if not table_exists(db, "papers"):
                return
            now = time.time()
            reopened = 0
            for paper_id, paper in paper_records.load_all(db).items():
                if paper.get("media_kind") == "web":
                    continue
                comp = paper.get("companion_html")
                if comp and comp.get("status") in {"failed", "unavailable"}:
                    reopened += _keep_in_tx(db, root, paper)
                if not comp or comp.get("status") not in {"queued", "fetching"}:
                    continue
                next_comp = comp.copy()
                next_comp["job_id"] = None
                if (root / paper_id / "web_snapshot.json").is_file() and next_comp.get("sha256"):
                    next_comp["status"] = "ready"
                    next_comp["error"] = None
                else:
                    next_comp["status"] = "failed"
                    next_comp["error"] = "服务重启导致伴随 HTML 同步中断，可重新同步"
                paper["companion_html"] = next_comp
                paper["updated_at"] = now
                paper_records.save(db, paper)
            if reopened:
                logger.info("opened %d web version(s) a failed refetch had closed", reopened)
    except sqlite3.Error:
        pass


class WebImportJobs:
    """Process-isolated background supervisor for web URL snapshot ingestion.

    Each scrape job runs in an independent child OS process by default so heavy
    HTML/LaTeXML parsing cannot block the web server's GIL, crashes/OOMs stay
    contained to the single job, and cancellation / timeout / server shutdown
    cleanly terminate the worker process.
    """

    MAX_HISTORY = 80
    DEFAULT_TIMEOUT_SECONDS = 90.0

    def __init__(
        self,
        *,
        data_root: Callable[[], Path],
        connect: Callable[[], sqlite3.Connection],
        public: PublicPaper,
        max_workers: int = 2,
        job_timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        isolation: str = "subprocess",
        worker_command_factory: Callable[[Path, Path], list[str]] | None = None,
    ) -> None:
        self._data_root = data_root
        self._connect = connect
        self._public = public
        self._max_workers = max(1, int(max_workers))
        self._job_timeout_seconds = max(1.0, float(job_timeout_seconds))
        self._isolation = isolation
        self._worker_command_factory = worker_command_factory or _default_worker_command
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._futures: dict[str, Future[Any]] = {}
        self._procs: dict[str, subprocess.Popen[str]] = {}
        self._cancelled: set[str] = set()
        self._executor: ThreadPoolExecutor | None = None

    def start(self) -> None:
        self._closed.clear()
        staging_root = self._data_root().resolve() / ".web-import-staging"
        if staging_root.is_dir():
            shutil.rmtree(staging_root, ignore_errors=True)
        _sync_rss_web_job(self._connect, data_root=self._data_root(), clear_all_stale=True)
        _clear_stale_companion_jobs(self._connect, data_root=self._data_root())

    def _pool(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._closed.is_set():
                raise WebSnapshotError("服务正在停止，已暂停接受新的抓取任务")
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=self._max_workers, thread_name_prefix="xuntu-web-supervisor"
                )
            return self._executor

    def close(self, timeout: float = 3.0) -> None:
        self._closed.set()
        with self._lock:
            pool = self._executor
            self._executor = None
            active_futures = list(self._futures.values())
            active_procs = list(self._procs.values())
        for proc in active_procs:
            _terminate_process(proc, grace=0.8)
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        if active_futures:
            wait_futures(active_futures, timeout=timeout)

    def _is_cancelled(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._cancelled

    def _update(self, job_id: str, **patch: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            if job_id in self._cancelled and patch.get("status") not in {None, "cancelled"}:
                return
            job.update(patch, updated_at=time.time())

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [dict(job) for job in self._jobs.values()]
        items.sort(key=lambda item: item["created_at"], reverse=True)
        return items

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job is not None else None

    def cancel(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job["status"] in {"completed", "failed", "cancelled"}:
                return dict(job)
            self._cancelled.add(job_id)
            now = time.time()
            job.update(
                status="cancelled",
                progress="已取消抓取",
                error="已手动取消该后台抓取任务",
                finished_at=now,
                updated_at=now,
            )
            proc = self._procs.get(job_id)
            fut = self._futures.get(job_id)
        if fut is not None:
            fut.cancel()
        if proc is not None:
            _terminate_process(proc, grace=1.0)
        _sync_rss_web_job(self._connect, job_id, data_root=self._data_root(), saved_paper_id=None)
        return self.get_job(job_id)

    def remove_job(self, job_id: str) -> bool:
        """Delete a finished (completed/failed/cancelled) job record from history."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            if job["status"] not in {"completed", "failed", "cancelled"}:
                raise WebSnapshotError("任务仍在运行中，请先取消后再移除")
            self._jobs.pop(job_id, None)
            self._cancelled.discard(job_id)
            return True

    def clear_finished(self) -> int:
        """Remove all finished (completed/failed/cancelled) job records from history."""
        with self._lock:
            finished_ids = [
                jid
                for jid, job in self._jobs.items()
                if job["status"] in {"completed", "failed", "cancelled"}
            ]
            for jid in finished_ids:
                self._jobs.pop(jid, None)
                self._cancelled.discard(jid)
            return len(finished_ids)

    def submit(
        self,
        *,
        url: str,
        title: str,
        archive_images: bool,
        replace_paper_id: str | None = None,
        prefer_html_only: bool = False,
        rss_entry_id: str | None = None,
        collection_id: str | None = None,
    ) -> dict[str, Any]:
        # Parse & validate target (DOI / arXiv / PDF URL / Web URL) and SSRF boundary synchronously.
        target = parse_batch_import_line(url)
        validated_url = str(target["url"])
        kind = str(target["kind"])
        pool = self._pool()
        job_id = uuid.uuid4().hex[:16]
        now = time.time()
        if kind == "doi" and not prefer_html_only:
            job_kind = "doi_import"
            initial_progress = "已加入队列：正在准备解析 DOI 题录与开放全文…"
        elif kind == "arxiv" and not prefer_html_only:
            job_kind = "arxiv_pdf_companion"
            initial_progress = "已加入队列：将优先下载 arXiv PDF 并同目录同步 HTML…"
        elif kind == "pdf_url" and not prefer_html_only:
            job_kind = "pdf_url"
            initial_progress = "已加入队列：准备下载 PDF 原文…"
        else:
            job_kind = "web_import"
            initial_progress = "已加入独立进程抓取队列…"

        record: dict[str, Any] = {
            "job_id": job_id,
            "url": validated_url,
            "title": title.strip() or (str(target["label"]) if kind in {"doi", "arxiv"} else ""),
            "archive_images": archive_images,
            "replace_paper_id": replace_paper_id,
            "collection_id": (collection_id or "").strip() or None,
            "job_kind": job_kind,
            "status": "queued",
            "progress": initial_progress,
            "paper": None,
            "error": None,
            "finished_at": None,
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            self._jobs[job_id] = record
            if len(self._jobs) > self.MAX_HISTORY:
                self._prune_finished_locked()
        if rss_entry_id:
            with closing(self._connect()) as db, db:
                if table_exists(db, "rss_entries"):
                    db.execute(
                        """
                        UPDATE rss_entries
                        SET saved_web_job_id = ?, is_read = 1, curated_at = ?,
                            follow_up_at = NULL, follow_up_note = ''
                        WHERE id = ?
                        """,
                        (job_id, now, rss_entry_id),
                    )
        fut = pool.submit(
            self._run,
            job_id,
            validated_url,
            title,
            archive_images,
            replace_paper_id,
            prefer_html_only,
            (collection_id or "").strip() or None,
            target,
        )
        with self._lock:
            self._futures[job_id] = fut
        fut.add_done_callback(lambda _f: self._on_future_done(job_id))
        return dict(record)

    def submit_companion_html(
        self,
        *,
        paper_id: str,
        url: str,
        title: str = "",
        archive_images: bool = True,
    ) -> dict[str, Any]:
        """Queue a co-located companion HTML fetch into an existing PDF paper's directory."""
        validated_url = validate_public_url(url)
        with self._lock:
            for existing in self._jobs.values():
                if (
                    existing.get("job_kind") == "companion_html"
                    and existing.get("target_paper_id") == paper_id
                    and existing.get("status") in {"queued", "fetching", "saving"}
                ):
                    return dict(existing)
        job_id = uuid.uuid4().hex[:16]
        now = time.time()
        _set_companion_status(
            self._data_root(),
            self._connect,
            paper_id,
            status="queued",
            url=validated_url,
            error=None,
            job_id=job_id,
        )
        record: dict[str, Any] = {
            "job_id": job_id,
            "url": validated_url,
            "title": title.strip(),
            "archive_images": archive_images,
            "replace_paper_id": None,
            "target_paper_id": paper_id,
            "job_kind": "companion_html",
            "status": "queued",
            "progress": "已加入伴随 HTML 同步队列（将写入同目录并共享图表公式）…",
            "paper": None,
            "error": None,
            "finished_at": None,
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            self._jobs[job_id] = record
            if len(self._jobs) > self.MAX_HISTORY:
                self._prune_finished_locked()
        pool = self._pool()
        fut = pool.submit(
            self._run_companion,
            job_id,
            validated_url,
            title,
            archive_images,
            paper_id,
        )
        with self._lock:
            self._futures[job_id] = fut
        fut.add_done_callback(lambda _f: self._on_future_done(job_id))
        return dict(record)

    def _prune_finished_locked(self) -> None:
        removable = sorted(
            (
                (k, v["created_at"])
                for k, v in self._jobs.items()
                if v["status"] in {"completed", "failed", "cancelled"}
            ),
            key=lambda pair: pair[1],
        )
        for old_id, _ in removable[: len(self._jobs) - self.MAX_HISTORY]:
            self._jobs.pop(old_id, None)
            self._cancelled.discard(old_id)

    def _on_future_done(self, job_id: str) -> None:
        with self._lock:
            self._futures.pop(job_id, None)
            self._procs.pop(job_id, None)

    def _use_subprocess(self) -> bool:
        if self._isolation != "subprocess":
            return False
        # Preserve in-process monkeypatching of fetch_safe_url in unit tests.
        return fetch_safe_url is _DEFAULT_FETCH_SAFE_URL

    def _run_subprocess(
        self,
        job_id: str,
        url: str,
        title: str,
        archive_images: bool,
        *,
        target_paper_id: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        staging_root = (self._data_root().resolve() / ".web-import-staging").resolve()
        staging_dir = (staging_root / job_id).resolve()
        if staging_dir.parent != staging_root:
            raise WebSnapshotError("临时抓取目录路径无效")
        staging_dir.mkdir(parents=True, exist_ok=True)
        input_path = staging_dir / "request.json"
        output_path = staging_dir / "result.json"
        req_payload: dict[str, Any] = {
            "url": url,
            "title": title,
            "archive_images": archive_images,
            "data_root": str(self._data_root().resolve()),
            "timeout_seconds": self._job_timeout_seconds,
        }
        if target_paper_id:
            req_payload["target_paper_id"] = target_paper_id
        input_path.write_text(
            json.dumps(req_payload, ensure_ascii=False),
            encoding="utf-8",
        )
        cmd = self._worker_command_factory(input_path, output_path)
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        src_dir = str(Path(__file__).resolve().parents[2])
        existing_pp = env.get("PYTHONPATH", "")
        if not getattr(sys, "frozen", False) and src_dir not in existing_pp.split(os.pathsep):
            env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing_pp}" if existing_pp else src_dir

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.Popen(
            cmd,
            # The desktop shell's stdin pipe is being read here (--watch-stdin); on Windows a child
            # that inherits it hangs as it starts (#99).
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=creationflags,
        )
        with self._lock:
            self._procs[job_id] = proc
        self._update(
            job_id,
            status="fetching",
            progress="正在独立进程中抓取并净化网页正文…",
        )

        stderr_chunks: list[str] = []

        def _read_stdout() -> None:
            if proc.stdout is None:
                return
            try:
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and event.get("event") == "progress":
                        patch: dict[str, Any] = {}
                        for key in ("status", "progress", "title"):
                            if key in event and event[key]:
                                patch[key] = event[key]
                        if patch:
                            self._update(job_id, **patch)
            except OSError:
                pass

        def _read_stderr() -> None:
            if proc.stderr is None:
                return
            total = 0
            try:
                for chunk in proc.stderr:
                    if total < 4096:
                        stderr_chunks.append(chunk)
                        total += len(chunk)
            except OSError:
                pass

        out_thread = threading.Thread(target=_read_stdout, daemon=True)
        err_thread = threading.Thread(target=_read_stderr, daemon=True)
        out_thread.start()
        err_thread.start()

        deadline = time.monotonic() + self._job_timeout_seconds
        try:
            while proc.poll() is None:
                if self._is_cancelled(job_id):
                    _terminate_process(proc, grace=1.0)
                    raise _JobCancelled()
                if self._closed.is_set():
                    _terminate_process(proc, grace=0.8)
                    raise WebSnapshotError("服务正在关闭，已终止独立抓取进程")
                if time.monotonic() >= deadline:
                    _terminate_process(proc, grace=1.0)
                    raise WebSnapshotError(
                        f"网页抓取超时（超过 {int(self._job_timeout_seconds)} 秒），已自动终止独立抓取进程"
                    )
                time.sleep(0.08)

            out_thread.join(timeout=1.5)
            err_thread.join(timeout=1.5)

            if self._is_cancelled(job_id):
                raise _JobCancelled()
            if self._closed.is_set():
                raise WebSnapshotError("服务正在关闭，未写入数据库")

            if output_path.is_file():
                try:
                    payload = json.loads(output_path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise WebSnapshotError("独立抓取进程返回了损坏的快照结果") from exc
                if payload.get("ok"):
                    return str(payload.get("fmt") or "html"), payload["snapshot"]
                raise WebSnapshotError(str(payload.get("error") or "后台抓取失败"))

            stderr_tail = "".join(stderr_chunks).strip().splitlines()
            detail = f"（{stderr_tail[-1][:160]}）" if stderr_tail else ""
            raise WebSnapshotError(
                f"独立抓取进程异常退出（exit={proc.returncode}），主服务未受影响{detail}"
            )
        finally:
            with self._lock:
                self._procs.pop(job_id, None)
            shutil.rmtree(staging_dir, ignore_errors=True)

    def _fetch_html_pipeline(
        self,
        job_id: str,
        url: str,
        title: str,
        archive_images: bool,
        *,
        target_paper_id: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        if self._use_subprocess():
            return self._run_subprocess(
                job_id, url, title, archive_images, target_paper_id=target_paper_id
            )
        return run_web_import_pipeline(
            url=url,
            title=title,
            archive_images=archive_images,
            data_root=self._data_root(),
            timeout_seconds=self._job_timeout_seconds,
            fetcher=fetch_safe_url,
            on_progress=lambda **patch: self._update(job_id, **patch),
            cancel_check=lambda: self._closed.is_set() or self._is_cancelled(job_id),
            target_paper_id=target_paper_id,
        )

    def _run_html_flow(
        self,
        job_id: str,
        url: str,
        title: str,
        archive_images: bool,
        replace_paper_id: str | None = None,
        collection_id: str | None = None,
    ) -> None:
        fmt, snapshot = self._fetch_html_pipeline(job_id, url, title, archive_images)
        if self._is_cancelled(job_id):
            _sync_rss_web_job(
                self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
            )
            return
        if self._closed.is_set():
            self._update(
                job_id,
                status="failed",
                progress="服务关闭",
                error="服务正在关闭，未写入数据库",
            )
            _sync_rss_web_job(
                self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
            )
            return

        self._update(job_id, status="saving", progress="正在写入本地数据库…")
        paper = _store_web_snapshot(
            data_root=self._data_root(),
            connect=self._connect,
            snapshot=snapshot,
            fmt=fmt,
            replace_paper_id=replace_paper_id,
        )
        _assign_paper_to_collection(self._connect, str(paper["id"]), collection_id)
        _sync_rss_web_job(
            self._connect,
            job_id,
            data_root=self._data_root(),
            saved_paper_id=str(paper["id"]),
        )
        self._update(
            job_id,
            status="completed",
            progress="抓取完成",
            title=paper["title"],
            paper=self._public(paper),
            error=None,
            finished_at=time.time(),
        )

    def _run_direct_pdf_flow(
        self,
        job_id: str,
        url: str,
        title: str,
        archive_images: bool,
        replace_paper_id: str | None = None,
        collection_id: str | None = None,
    ) -> None:
        self._update(job_id, status="fetching", progress="正在安全下载 PDF 原文…")
        timeout_sec = max(5, min(60, int(self._job_timeout_seconds)))
        fetch_kwargs: dict[str, Any] = {"max_bytes": MAX_PDF_BYTES}
        if fetch_safe_url is _DEFAULT_FETCH_SAFE_URL:
            fetch_kwargs["timeout"] = timeout_sec
        final_url, _ctype, raw_bytes = fetch_safe_url(url, **fetch_kwargs)
        if self._is_cancelled(job_id):
            raise _JobCancelled()
        if self._closed.is_set():
            raise WebSnapshotError("服务正在关闭，已终止下载")

        if not raw_bytes.lstrip().startswith(b"%PDF-"):
            # Some links ending in `.pdf` redirect to an HTML landing page; fall back seamlessly.
            self._run_html_flow(
                job_id, final_url or url, title, archive_images, replace_paper_id, collection_id
            )
            return

        self._update(job_id, status="saving", progress="正在校验并入库 PDF 原文…")
        leaf = Path(urlsplit(final_url or url).path).name or "paper.pdf"
        meta = {"title": title.strip()} if title.strip() else None
        try:
            paper = _import_pdf_bytes_with_meta(
                data_root=self._data_root(),
                connect=self._connect,
                pdf_bytes=raw_bytes,
                filename=leaf,
                origin_url=final_url or url,
                import_source="url_pdf",
                meta=meta,
            )
        except (PDFTooLarge, PaperImportError) as exc:
            raise WebSnapshotError(str(exc)) from exc
        _assign_paper_to_collection(self._connect, str(paper["id"]), collection_id)
        _sync_rss_web_job(
            self._connect, job_id, data_root=self._data_root(), saved_paper_id=str(paper["id"])
        )
        self._update(
            job_id,
            status="completed",
            progress="PDF 原文已下载入库",
            title=paper["title"],
            paper=self._public(paper),
            error=None,
            finished_at=time.time(),
        )

    def _run_doi_flow(
        self,
        job_id: str,
        doi: str,
        title: str,
        archive_images: bool,
        collection_id: str | None = None,
    ) -> None:
        existing = _find_paper_by_doi(self._connect, doi)
        if existing is not None:
            _assign_paper_to_collection(self._connect, str(existing["id"]), collection_id)
            self._update(
                job_id,
                status="completed",
                progress="文献库中已存在该 DOI 文献，已保留并同步归类",
                title=str(existing.get("title") or f"DOI: {doi}"),
                paper=self._public(existing),
                error=None,
                finished_at=time.time(),
            )
            return

        self._update(
            job_id,
            status="fetching",
            progress="正在查询 DOI 题录与开放获取原文（OpenAlex / Crossref）…",
        )
        timeout_sec = max(5, min(40, int(self._job_timeout_seconds)))
        meta = _resolve_doi_via_safe_fetch(doi, timeout_sec=timeout_sec)
        if self._is_cancelled(job_id):
            raise _JobCancelled()
        if self._closed.is_set():
            raise WebSnapshotError("服务正在关闭，已终止解析")
        if meta is None:
            raise WebSnapshotError(f"无法从 OpenAlex / Crossref 解析 DOI（{doi}），请核对编号或网络")
        if title.strip() and not meta.get("title"):
            meta["title"] = title.strip()

        # 1. If OpenAlex links an arXiv preprint, use the PDF + companion HTML pipeline and enrich DOI metadata.
        if meta.get("arxiv_id"):
            arxiv_id = str(meta["arxiv_id"])
            self._run_arxiv_pdf_first(
                job_id,
                f"https://arxiv.org/abs/{arxiv_id}",
                arxiv_id,
                str(meta.get("title") or title),
                archive_images,
                None,
                collection_id=collection_id,
                extra_meta=meta,
            )
            return

        # 2. Try lawful open-access PDF URL if available.
        oa_pdf_url = meta.get("oa_pdf_url")
        if isinstance(oa_pdf_url, str) and oa_pdf_url:
            self._update(job_id, status="fetching", progress="发现开放获取链接，正在尝试下载 PDF…")
            try:
                fetch_kwargs: dict[str, Any] = {"max_bytes": MAX_PDF_BYTES}
                if fetch_safe_url is _DEFAULT_FETCH_SAFE_URL:
                    fetch_kwargs["timeout"] = timeout_sec
                final_url, _ctype, raw_bytes = fetch_safe_url(oa_pdf_url, **fetch_kwargs)
                if self._is_cancelled(job_id):
                    raise _JobCancelled()
                if raw_bytes.lstrip().startswith(b"%PDF-"):
                    self._update(job_id, status="saving", progress="正在入库开放获取 PDF 原文…")
                    leaf = Path(urlsplit(final_url or oa_pdf_url).path).name or f"{doi}.pdf"
                    paper = _import_pdf_bytes_with_meta(
                        data_root=self._data_root(),
                        connect=self._connect,
                        pdf_bytes=raw_bytes,
                        filename=leaf,
                        origin_url=f"https://doi.org/{doi}",
                        import_source="doi",
                        meta=meta,
                    )
                    _assign_paper_to_collection(self._connect, str(paper["id"]), collection_id)
                    self._update(
                        job_id,
                        status="completed",
                        progress="已导入 DOI 开放获取 PDF 全文",
                        title=paper["title"],
                        paper=self._public(paper),
                        error=None,
                        finished_at=time.time(),
                    )
                    return
            except _JobCancelled:
                raise
            except Exception:
                logger.info(
                    "Open-access PDF unavailable for DOI %s; saving metadata stub", doi
                )

        # 3. Paywalled / no OA PDF: persist clean metadata-only record (`pdf_detached=True`) for later PDF attachment.
        self._update(job_id, status="saving", progress="未找到开放 PDF，正在保存 DOI 题录…")
        stub = _store_doi_metadata_stub(connect=self._connect, doi=doi, meta=meta)
        _assign_paper_to_collection(self._connect, str(stub["id"]), collection_id)
        self._update(
            job_id,
            status="completed",
            progress="已导入 DOI 题录（待补齐 PDF，可点击行内「补齐 PDF」关联本地原文）",
            title=stub["title"],
            paper=self._public(stub),
            error=None,
            finished_at=time.time(),
        )

    def _run_arxiv_pdf_first(
        self,
        job_id: str,
        url: str,
        arxiv_id: str,
        title: str,
        archive_images: bool,
        replace_paper_id: str | None = None,
        collection_id: str | None = None,
        extra_meta: dict[str, Any] | None = None,
    ) -> None:
        urls = canonical_arxiv_urls(arxiv_id)
        self._update(job_id, status="fetching", progress="正在优先下载 arXiv PDF 原文…")
        timeout_sec = max(5, min(60, int(self._job_timeout_seconds)))
        fetch_kwargs: dict[str, Any] = {"max_bytes": MAX_PDF_BYTES}
        if fetch_safe_url is _DEFAULT_FETCH_SAFE_URL:
            fetch_kwargs["timeout"] = timeout_sec
        _final_pdf_url, _ctype, raw_bytes = fetch_safe_url(urls["pdf_url"], **fetch_kwargs)

        if self._is_cancelled(job_id):
            raise _JobCancelled()
        if self._closed.is_set():
            raise WebSnapshotError("服务正在关闭，已终止下载")

        if not raw_bytes.lstrip().startswith(b"%PDF-"):
            if "/pdf/" in url.lower():
                raise WebSnapshotError("目标 arXiv 链接未返回有效的 PDF 文件")
            self._run_html_flow(
                job_id, url, title, archive_images, replace_paper_id, collection_id
            )
            return

        self._update(job_id, status="saving", progress="正在入库 arXiv PDF 原文…")
        try:
            pdf_paper = _import_arxiv_pdf_bytes(
                data_root=self._data_root(),
                connect=self._connect,
                pdf_bytes=raw_bytes,
                arxiv_id=arxiv_id,
                title=title,
                urls=urls,
            )
        except (PDFTooLarge, PaperImportError) as exc:
            raise WebSnapshotError(str(exc)) from exc

        if extra_meta:
            patched = _patch_paper_metadata(
                self._connect, str(pdf_paper["id"]), extra_meta, origin_url=urls["abs_url"]
            )
            if patched is not None:
                pdf_paper = patched
        pdf_id = str(pdf_paper["id"])
        _assign_paper_to_collection(self._connect, pdf_id, collection_id)
        _sync_rss_web_job(
            self._connect,
            job_id,
            data_root=self._data_root(),
            saved_paper_id=pdf_id,
        )
        kept = keep_web_version(self._data_root(), self._connect, pdf_id)
        if kept is not None:
            self._update(
                job_id,
                status="completed",
                progress="文献库中已有这篇论文和它的网页版，未重新抓取网页版",
                title=kept["title"],
                paper=self._public(kept),
                error=None,
                finished_at=time.time(),
            )
            return
        _set_companion_status(
            self._data_root(),
            self._connect,
            pdf_id,
            status="fetching",
            url=urls["html_url"],
            error=None,
            job_id=job_id,
        )
        self._update(
            job_id,
            status="fetching",
            progress="PDF 已就绪，正在同目录同步抓取 HTML 与图表公式…",
            title=pdf_paper["title"],
            paper=self._public(pdf_paper),
        )

        try:
            _fmt, snapshot = self._fetch_html_pipeline(
                job_id,
                urls["html_url"],
                pdf_paper.get("title") or title,
                archive_images,
                target_paper_id=pdf_id,
            )
            if self._is_cancelled(job_id):
                _set_companion_status(
                    self._data_root(),
                    self._connect,
                    pdf_id,
                    status="failed",
                    url=urls["html_url"],
                    error="已取消伴随 HTML 同步",
                    fetched_at=time.time(),
                    job_id=None,
                )
                raise _JobCancelled()
            if self._closed.is_set():
                raise WebSnapshotError("服务正在关闭，伴随 HTML 尚未写入")
            updated_paper = _store_companion_web_snapshot(
                data_root=self._data_root(),
                connect=self._connect,
                paper_id=pdf_id,
                snapshot=snapshot,
                url=urls["html_url"],
            )
            self._update(
                job_id,
                status="completed",
                progress="PDF 与同目录 HTML 图表公式同步完成",
                title=updated_paper["title"],
                paper=self._public(updated_paper),
                error=None,
                finished_at=time.time(),
            )
        except _JobCancelled:
            raise
        except Exception as comp_exc:
            err_msg = str(comp_exc)
            is_unavail = "404" in err_msg or "未找到" in err_msg
            updated = _set_companion_status(
                self._data_root(),
                self._connect,
                pdf_id,
                status="unavailable" if is_unavail else "failed",
                url=urls["html_url"],
                error=("arXiv 官网暂未提供该论文的 HTML 版本" if is_unavail else err_msg),
                fetched_at=time.time(),
                job_id=None,
            )
            final_paper = updated or pdf_paper
            self._update(
                job_id,
                status="completed",
                progress=(
                    "PDF 原文已入库（官网暂无可用 HTML，已启用 PDF 原生图表识别）"
                    if is_unavail
                    else "PDF 原文已入库（伴随 HTML 同步失败，可稍后重试）"
                ),
                title=final_paper["title"],
                paper=self._public(final_paper),
                error=None,
                finished_at=time.time(),
            )

    def _run_companion(
        self,
        job_id: str,
        url: str,
        title: str,
        archive_images: bool,
        paper_id: str,
    ) -> None:
        try:
            if self._is_cancelled(job_id) or self._closed.is_set():
                _set_companion_status(
                    self._data_root(),
                    self._connect,
                    paper_id,
                    status="failed",
                    url=url,
                    error="伴随 HTML 同步已中止",
                    fetched_at=time.time(),
                    job_id=None,
                )
                return
            _set_companion_status(
                self._data_root(),
                self._connect,
                paper_id,
                status="fetching",
                url=url,
                error=None,
                job_id=job_id,
            )
            self._update(
                job_id, status="fetching", progress="正在同目录同步抓取 arXiv HTML 与图表公式…"
            )
            _fmt, snapshot = self._fetch_html_pipeline(
                job_id,
                url,
                title,
                archive_images,
                target_paper_id=paper_id,
            )
            if self._is_cancelled(job_id):
                raise _JobCancelled()
            if self._closed.is_set():
                raise WebSnapshotError("服务正在关闭，未写入伴随 HTML")
            self._update(job_id, status="saving", progress="正在对齐 HTML 图表公式到 PDF 页面…")
            updated_paper = _store_companion_web_snapshot(
                data_root=self._data_root(),
                connect=self._connect,
                paper_id=paper_id,
                snapshot=snapshot,
                url=url,
            )
            self._update(
                job_id,
                status="completed",
                progress="伴随 HTML 已写入同目录并共享图表公式",
                title=updated_paper["title"],
                paper=self._public(updated_paper),
                error=None,
                finished_at=time.time(),
            )
        except _JobCancelled:
            _set_companion_status(
                self._data_root(),
                self._connect,
                paper_id,
                status="failed",
                url=url,
                error="已手动取消同步",
                fetched_at=time.time(),
                job_id=None,
            )
            self._update(
                job_id,
                status="cancelled",
                progress="已取消同步",
                error="已手动取消该伴随 HTML 同步任务",
                finished_at=time.time(),
            )
        except Exception as exc:
            err_msg = str(exc)
            is_unavail = "404" in err_msg or "未找到" in err_msg
            updated = _set_companion_status(
                self._data_root(),
                self._connect,
                paper_id,
                status="unavailable" if is_unavail else "failed",
                url=url,
                error=("arXiv 官网暂未提供该论文的 HTML 版本" if is_unavail else err_msg),
                fetched_at=time.time(),
                job_id=None,
            )
            if self._is_cancelled(job_id):
                return
            if updated and (updated.get("companion_html") or {}).get("status") == "ready":
                self._update(
                    job_id,
                    status="failed",
                    progress="伴随 HTML 同步失败",
                    paper=self._public(updated),
                    error=f"没有抓到新的网页版，原来的网页版和高亮都还在（{err_msg}）",
                    finished_at=time.time(),
                )
            elif is_unavail:
                self._update(
                    job_id,
                    status="completed",
                    progress="arXiv 官网暂无该论文 HTML 版本，已保留 PDF 原生识别",
                    paper=self._public(updated) if updated else None,
                    error=None,
                    finished_at=time.time(),
                )
            else:
                self._update(
                    job_id,
                    status="failed",
                    progress="伴随 HTML 同步失败",
                    paper=self._public(updated) if updated else None,
                    error=err_msg,
                    finished_at=time.time(),
                )

    def _run(
        self,
        job_id: str,
        url: str,
        title: str,
        archive_images: bool,
        replace_paper_id: str | None = None,
        prefer_html_only: bool = False,
        collection_id: str | None = None,
        target: dict[str, Any] | None = None,
    ) -> None:
        try:
            if self._is_cancelled(job_id):
                _sync_rss_web_job(
                    self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
                )
                return
            if self._closed.is_set():
                self._update(
                    job_id,
                    status="failed",
                    progress="服务关闭",
                    error="服务正在关闭，抓取已中断",
                )
                _sync_rss_web_job(
                    self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
                )
                return

            kind = str((target or {}).get("kind") or "")
            if target and kind == "doi" and not prefer_html_only and not replace_paper_id:
                self._run_doi_flow(
                    job_id, str(target["doi"]), title, archive_images, collection_id
                )
                return

            arxiv_id = (
                None
                if prefer_html_only
                else (target or {}).get("arxiv_id") or extract_arxiv_id_from_url_or_text(url)
            )
            if arxiv_id and not (replace_paper_id and replace_paper_id.startswith("web-")):
                self._run_arxiv_pdf_first(
                    job_id,
                    url,
                    str(arxiv_id),
                    title,
                    archive_images,
                    replace_paper_id,
                    collection_id=collection_id,
                )
                return

            if kind == "pdf_url" and not prefer_html_only and not replace_paper_id:
                self._run_direct_pdf_flow(
                    job_id, url, title, archive_images, replace_paper_id, collection_id
                )
                return

            self._run_html_flow(
                job_id, url, title, archive_images, replace_paper_id, collection_id
            )
        except _JobCancelled:
            _sync_rss_web_job(
                self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
            )
            self._update(
                job_id,
                status="cancelled",
                progress="已取消抓取",
                error="已手动取消该后台抓取任务",
                finished_at=time.time(),
            )
        except WebSnapshotError as error:
            _sync_rss_web_job(
                self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
            )
            if self._is_cancelled(job_id):
                return
            self._update(
                job_id,
                status="failed",
                progress="抓取失败",
                error=str(error),
                finished_at=time.time(),
            )
        except Exception as error:
            _sync_rss_web_job(
                self._connect, job_id, data_root=self._data_root(), saved_paper_id=None
            )
            if self._is_cancelled(job_id):
                return
            self._update(
                job_id,
                status="failed",
                progress="抓取失败",
                error=f"后台抓取发生异常：{error}",
                finished_at=time.time(),
            )
