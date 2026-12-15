"""Persisted, single-worker parse jobs running local/API VLM on metrail-source@1."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from xuntu.core.ai_provider import AIProviderError, resolve_role_model_config
from xuntu.library.paper_store import open_verified_pdf, source_pdf_path
from xuntu.parsing.arxiv_companion import (
    load_or_build_companion_materials,
    merge_canonical_and_companion_materials,
)
from xuntu.parsing.cloud_parse import CloudParseCancelled, CloudParseClient, CloudParseError
from xuntu.parsing.document import normalize, normalize_structure
from xuntu.parsing.local_vlm import (
    DEFAULT_VLM_CHUNK_SIZE,
    LocalVlmCancelled,
    LocalVlmError,
    LocalVlmParser,
    clear_checkpoint_dir,
    load_checkpoint_pages,
)
from xuntu.parsing.parse_artifacts import CANONICAL_PROVIDERS, load_verified_parse
from xuntu.parsing.pdf_figure_extractor import extract_pdf_visuals, parse_caption_label
from xuntu.parsing.vlm_bbox_loop import RectTuple, repair_transposed_structure_page

MAX_RESULT_BYTES = 32 * 1024 * 1024
ACTIVE_JOB_PROVIDERS = frozenset({"local_vlm", "cloud_hybrid", "cloud_only"})
_LOCAL_ONLY_BLOCKED_MESSAGE = "该文献已标记为仅限本地（local_only），已拦截云端哈希查询与解析"


class ParseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retry: bool = False
    confirm_resubmit: bool = False
    force: bool = False
    mode: Literal["local_vlm", "cloud_hybrid", "cloud_only"] | None = None


def atomic_write(path: Path, content: bytes):
    temporary = path.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class ParseJobs:
    def __init__(
        self,
        *,
        connect,
        data_root,
        settings,
        get_paper,
        vlm_factory=LocalVlmParser,
        cloud_factory=CloudParseClient,
    ):
        self.connect, self.data_root = connect, data_root
        self.settings, self.get_paper = settings, get_paper
        self.vlm_factory = vlm_factory
        self.cloud_factory = cloud_factory
        self.stop = threading.Event()
        self.thread = None
        self._cancel_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}

    def _is_local_only_paper(self, paper: dict) -> bool:
        if paper.get("visibility_policy") == "local_only":
            return True
        paper_id = str(paper.get("id") or "").strip()
        if not paper_id:
            return False
        try:
            with closing(self.connect()) as db:
                row = db.execute(
                    "SELECT visibility_policy FROM materials WHERE id=?",
                    (paper_id,),
                ).fetchone()
                return bool(row and row[0] == "local_only")
        except sqlite3.OperationalError:
            return False

    @staticmethod
    def initialize(db):
        db.execute(
            "CREATE TABLE IF NOT EXISTS parse_jobs (paper_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
        )

    def _cancel_event(self, token: str) -> threading.Event:
        with self._cancel_lock:
            return self._cancel_events.setdefault(token, threading.Event())

    def _signal_cancel(self, token: str | None) -> None:
        if not token:
            return
        with self._cancel_lock:
            ev = self._cancel_events.setdefault(token, threading.Event())
            ev.set()

    def _clear_cancel(self, token: str | None) -> None:
        if not token:
            return
        with self._cancel_lock:
            self._cancel_events.pop(token, None)

    def _vlm_checkpoint_root(self, paper_id: str) -> Path:
        return self.data_root() / paper_id / ".vlm_checkpoint"

    def _vlm_checkpoint_dir(self, paper_id: str, source_sha256: str) -> Path:
        return self._vlm_checkpoint_root(paper_id) / source_sha256[:16]

    def read(self, ident):
        with closing(self.connect()) as db:
            row = db.execute("SELECT payload FROM parse_jobs WHERE paper_id=?", (ident,)).fetchone()
        return json.loads(row[0]) if row else None

    def request(self, ident, body: ParseRequest):
        values = self.settings.read()["values"]
        mode = body.mode or values.get("parser_mode") or "local_vlm"
        resolved_vlm: dict | None = None
        vlm_error: AIProviderError | None = None
        try:
            resolved_vlm = resolve_role_model_config(values, "vlm")
        except AIProviderError as error:
            vlm_error = error

        cloud_client: CloudParseClient | None = None
        cloud_error: Exception | None = None
        if mode in {"cloud_hybrid", "cloud_only"}:
            try:
                cloud_client = self.cloud_factory(values)
            except (CloudParseError, AIProviderError) as error:
                cloud_error = error

        if mode == "local_vlm" and vlm_error is not None:
            raise HTTPException(422, str(vlm_error)) from vlm_error
        if mode == "cloud_only" and cloud_error is not None:
            raise HTTPException(422, str(cloud_error)) from cloud_error
        if mode == "cloud_hybrid" and cloud_error is not None and vlm_error is not None:
            raise HTTPException(422, str(vlm_error)) from vlm_error

        paper = self.get_paper(ident)
        if paper.get("media_kind", "pdf") != "pdf":
            raise HTTPException(409, "网页快照不支持 PDF 解析流程")
        local_only = self._is_local_only_paper(paper)
        if mode == "cloud_only" and local_only:
            raise HTTPException(409, _LOCAL_ONLY_BLOCKED_MESSAGE)
        if mode == "cloud_hybrid" and local_only and vlm_error is not None:
            raise HTTPException(422, str(vlm_error)) from vlm_error
        with open_verified_pdf(self.data_root(), paper):
            pass
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            paper = json.loads(
                db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()[0]
            )
            row = db.execute("SELECT payload FROM parse_jobs WHERE paper_id=?", (ident,)).fetchone()
            previous = json.loads(row[0]) if row else None
            if previous and previous["state"] in {"queued", "uploading", "parsing"}:
                return paper
            if paper["state"] == "ready" and not body.force:
                return paper
            if paper["state"] not in {"imported", "error", "cancelled", "ready"}:
                raise HTTPException(409, "已有其他解析任务，请先处理原任务")
            if paper["state"] == "error" and not body.retry and not body.force:
                raise HTTPException(409, "解析失败，请明确选择重试")
            if (
                paper["state"] == "error"
                and not body.force
                and (
                    not previous
                    or paper.get("parser_provider")
                    not in (CANONICAL_PROVIDERS | ACTIVE_JOB_PROVIDERS)
                )
            ):
                raise HTTPException(409, "此失败任务不属于当前标准协议接入，未替换原解析身份")
            now = time.time()
            config = {**values, "parser_mode": mode}
            if (
                mode in {"cloud_hybrid", "cloud_only"}
                and cloud_client is not None
                and not local_only
            ):
                service_url = getattr(cloud_client, "base_url", "") or "xuntu-cloud"
            elif resolved_vlm is not None:
                service_url = resolved_vlm["base_url"] or f"pydantic-ai:{resolved_vlm['provider']}"
            else:
                service_url = "xuntu-cloud"
            previous_ready = (
                {
                    "state": "ready",
                    "parser_provider": paper.get("parser_provider"),
                    "parse_service_url": paper.get("parse_service_url"),
                    "remote_id": paper.get("remote_id"),
                }
                if paper["state"] == "ready"
                else None
            )
            if body.force:
                clear_checkpoint_dir(self._vlm_checkpoint_root(ident))
            token = uuid.uuid4().hex
            job = {
                "token": token,
                "paper_id": ident,
                "provider": mode,
                "source_sha256": paper["sha256"],
                "state": "queued",
                "remote_id": None,
                "settings": config,
                "started_at": now,
                "next_poll": now,
                "error": None,
                "uncertain": False,
                "progress": None,
                "previous_ready": previous_ready,
                "cloud_fallback_active": False,
                "vlm_deferred_pages": [],
                "vlm_retry_rounds": 0,
                "vlm_last_errors": {},
            }
            paper.update(
                state=job["state"],
                parser_provider=mode,
                error=None,
                remote_id=None,
                updated_at=now,
                parse_uncertain=False,
                parse_service_url=service_url,
                parse_progress=None,
            )
            db.execute(
                "INSERT INTO parse_jobs VALUES (?,?) ON CONFLICT(paper_id) DO UPDATE SET payload=excluded.payload",
                (ident, json.dumps(job)),
            )
            db.execute("UPDATE papers SET payload=? WHERE id=?", (json.dumps(paper), ident))
        return paper

    def cancel(self, ident: str):
        token_to_cancel: str | None = None
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            paper_row = db.execute("SELECT payload FROM papers WHERE id=?", (ident,)).fetchone()
            if paper_row is None:
                raise HTTPException(404, "论文不存在")
            paper = json.loads(paper_row[0])
            row = db.execute("SELECT payload FROM parse_jobs WHERE paper_id=?", (ident,)).fetchone()
            current = json.loads(row[0]) if row else None
            if not current or current["state"] not in {"queued", "uploading", "parsing"}:
                raise HTTPException(409, "当前没有运行中的解析任务")
            token_to_cancel = current.get("token")
            previous_ready = current.get("previous_ready")
            current.update(
                token=uuid.uuid4().hex,
                state="cancelled",
                error=None,
                progress=None,
            )
            if previous_ready:
                paper.update(
                    state="ready",
                    parser_provider=previous_ready.get("parser_provider"),
                    parse_service_url=previous_ready.get("parse_service_url"),
                    remote_id=previous_ready.get("remote_id"),
                    error=None,
                    parse_uncertain=False,
                    parse_progress=None,
                    updated_at=time.time(),
                )
            else:
                paper.update(
                    state="cancelled",
                    error=None,
                    parse_uncertain=False,
                    parse_progress=None,
                    updated_at=time.time(),
                )
            db.execute(
                "UPDATE parse_jobs SET payload=? WHERE paper_id=?",
                (json.dumps(current), ident),
            )
            db.execute("UPDATE papers SET payload=? WHERE id=?", (json.dumps(paper), ident))
        self._signal_cancel(token_to_cancel)
        return paper

    def update(self, job, **changes):
        paper_changes = changes.pop("paper_changes", {})
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT payload FROM parse_jobs WHERE paper_id=?", (job["paper_id"],)
            ).fetchone()
            current = json.loads(row[0]) if row else None
            if not current or current["token"] != job["token"]:
                return False
            current.update(changes)
            paper = json.loads(
                db.execute("SELECT payload FROM papers WHERE id=?", (job["paper_id"],)).fetchone()[
                    0
                ]
            )
            paper.update(
                state=current["state"],
                error=current.get("error"),
                remote_id=current.get("remote_id"),
                parse_uncertain=current.get("uncertain", False),
                parse_progress=current.get("progress"),
                updated_at=time.time(),
                **paper_changes,
            )
            db.execute(
                "UPDATE parse_jobs SET payload=? WHERE paper_id=?",
                (json.dumps(current), job["paper_id"]),
            )
            db.execute(
                "UPDATE papers SET payload=? WHERE id=?", (json.dumps(paper), job["paper_id"])
            )
        job.update(current)
        return True

    def start(self):
        self.stop.clear()
        # Do not replay an upload or mid-flight local VLM parse after a process interruption.
        with closing(self.connect()) as db:
            jobs = [json.loads(row[0]) for row in db.execute("SELECT payload FROM parse_jobs")]
        for job in jobs:
            provider = job.get("provider", "local_vlm")
            if job["state"] == "uploading" or (
                provider not in ACTIVE_JOB_PROVIDERS and job["state"] in {"queued", "parsing"}
            ):
                self.update(
                    job,
                    state="error",
                    uncertain=False,
                    progress=None,
                    error="远程 Metrail 服务已移除，请配置 VLM 模型后点击重试",
                )
            elif provider in ACTIVE_JOB_PROVIDERS and job["state"] == "parsing":
                # Chunked VLM checkpoints & idempotent cloud lookup can resume automatically.
                self.update(
                    job,
                    state="queued",
                    uncertain=False,
                    next_poll=time.time(),
                    vlm_deferred_pages=[],
                    vlm_retry_rounds=0,
                    error=None,
                )
        self.thread = threading.Thread(target=self.run, name="xuntu-parser", daemon=True)
        self.thread.start()

    def close(self, timeout: float = 5.0):
        self.stop.set()
        with self._cancel_lock:
            for ev in self._cancel_events.values():
                ev.set()
        thread = self.thread
        if thread:
            thread.join(timeout=timeout)
            if not thread.is_alive():
                self.thread = None

    def run(self):
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception:
                import logging

                logging.getLogger(__name__).exception("Parser worker iteration failed")
            self.stop.wait(1)

    def tick(self):
        with closing(self.connect()) as db:
            jobs = [json.loads(row[0]) for row in db.execute("SELECT payload FROM parse_jobs")]
        for job in jobs:
            if self.stop.is_set():
                break
            if job["state"] in {"queued", "parsing"} and job.get("next_poll", 0) <= time.time():
                self.step(job)

    def step(self, job):
        provider = job.get("provider")
        if provider == "local_vlm":
            self._step_local_vlm(job)
            return
        if provider in {"cloud_hybrid", "cloud_only"}:
            self._step_cloud_parse(job)
            return
        self.update(
            job,
            state="error",
            uncertain=False,
            progress=None,
            error="远程 Metrail 服务已移除，请配置 VLM 模型后点击重试",
        )

    def _fallback_to_local_vlm(self, job, *, reason: str) -> None:
        try:
            resolve_role_model_config(job["settings"], "vlm")
        except AIProviderError as error:
            raise CloudParseError(
                f"{reason}，且未配置可用的本机/自带 VLM 回退模型：{error}"
            ) from error
        self.update(job, cloud_fallback_active=True)
        self._step_local_vlm(job)

    def _step_cloud_parse(self, job):
        if job.get("cloud_fallback_active"):
            self._step_local_vlm(job)
            return

        token = job["token"]
        cancel_ev = self._cancel_event(token)
        provider = job.get("provider", "cloud_hybrid")
        clear_cancel_here = True
        try:
            paper = self.get_paper(job["paper_id"])
            if paper["sha256"] != job["source_sha256"]:
                raise CloudParseError("论文原文身份已改变，未接收解析结果")
            with open_verified_pdf(self.data_root(), paper):
                pass
            pdf_path = source_pdf_path(self.data_root(), paper["id"])
            total = len(paper["pdf_info"]["pages"])

            if self._is_local_only_paper(paper):
                if provider == "cloud_only":
                    raise CloudParseError(_LOCAL_ONLY_BLOCKED_MESSAGE)
                clear_cancel_here = False
                self._fallback_to_local_vlm(job, reason="仅限本地文献已跳过云端查询")
                return

            if not self.update(
                job,
                state="parsing",
                progress={
                    "phase": "cloud_lookup",
                    "backend": "xuntu_cloud",
                    "done": 0,
                    "total": total,
                    "detail": "正在核对云端 SHA-256 解析缓存…",
                },
            ):
                return

            try:
                cloud = self.cloud_factory(job["settings"])
                lookup = cloud.lookup_sha256(paper["sha256"], total)
            except CloudParseCancelled:
                return
            except (CloudParseError, AIProviderError, OSError) as error:
                if provider == "cloud_only":
                    raise CloudParseError(str(error)) from error
                clear_cancel_here = False
                self._fallback_to_local_vlm(job, reason=f"云端 SHA-256 缓存查询失败（{error}）")
                return

            service_url = getattr(cloud, "base_url", "") or lookup.service_url or "xuntu-cloud"
            if lookup.hit:
                try:
                    self._publish_artifacts(
                        job,
                        paper,
                        chunks=lookup.chunks,
                        raw_structure=lookup.raw_structure,
                        provider="cloud_parse",
                        service_url=lookup.service_url or service_url,
                        backend=lookup.backend or "cloud_cache",
                    )
                    return
                except (ValueError, KeyError, TypeError, IndexError) as error:
                    if provider == "cloud_only":
                        raise CloudParseError(f"云端缓存产物核验失败：{error}") from error
                    clear_cancel_here = False
                    self._fallback_to_local_vlm(job, reason=f"云端缓存产物校验未通过（{error}）")
                    return

            upload_on_miss = bool(job["settings"].get("cloud_upload_on_miss", False))
            if not upload_on_miss and provider == "cloud_hybrid":
                clear_cancel_here = False
                self._fallback_to_local_vlm(job, reason="云端 SHA-256 缓存未命中")
                return

            if not self.update(
                job,
                state="parsing",
                progress={
                    "phase": "parse",
                    "backend": "xuntu_cloud",
                    "done": 0,
                    "total": total,
                    "detail": "云端缓存未命中，正在提交 PDF 进行云端解析…",
                },
            ):
                return

            def on_cloud_progress(progress: dict) -> None:
                self.update(job, progress=progress)

            try:
                chunks, raw_structure, backend = cloud.submit_and_poll(
                    pdf_path,
                    paper["sha256"],
                    is_cancelled=lambda: cancel_ev.is_set() or self.stop.is_set(),
                    on_progress=on_cloud_progress,
                )
                if cancel_ev.is_set():
                    return
                self._publish_artifacts(
                    job,
                    paper,
                    chunks=chunks,
                    raw_structure=raw_structure,
                    provider="cloud_parse",
                    service_url=service_url,
                    backend=backend or "cloud_parse",
                )
            except (CloudParseCancelled, LocalVlmCancelled):
                return
            except (
                CloudParseError,
                AIProviderError,
                ValueError,
                KeyError,
                TypeError,
                IndexError,
            ) as error:
                if provider == "cloud_only":
                    raise CloudParseError(str(error)) from error
                clear_cancel_here = False
                self._fallback_to_local_vlm(job, reason=f"云端解析提交/校验失败（{error}）")
        except (CloudParseCancelled, LocalVlmCancelled):
            return
        except Exception as error:
            if not cancel_ev.is_set():
                self.update(
                    job,
                    state="error",
                    uncertain=False,
                    progress=None,
                    error=str(error)[:500],
                )
        finally:
            if clear_cancel_here:
                self._clear_cancel(token)

    def _step_local_vlm(self, job):
        token = job["token"]
        cancel_ev = self._cancel_event(token)
        try:
            paper = self.get_paper(job["paper_id"])
            if paper["sha256"] != job["source_sha256"]:
                raise LocalVlmError("论文原文身份已改变，未接收解析结果")
            with open_verified_pdf(self.data_root(), paper):
                pass
            pdf_path = source_pdf_path(self.data_root(), paper["id"])
            parser = self.vlm_factory(job["settings"])
            page_infos = paper["pdf_info"]["pages"]
            total = len(page_infos)
            vlm_cfg = resolve_role_model_config(job["settings"], "vlm")
            backend_label = f"{vlm_cfg['provider']}:{vlm_cfg['model_name']}"
            service_url = vlm_cfg["base_url"] or f"pydantic-ai:{vlm_cfg['provider']}"

            def on_progress(progress: dict) -> None:
                self.update(job, progress=progress)

            # Backward-compatible path for simple/mock parsers without chunked checkpoint API.
            if not hasattr(parser, "parse_pdf_chunk"):
                if not self.update(
                    job,
                    state="parsing",
                    progress={
                        "phase": "vlm_parse",
                        "backend": vlm_cfg["model_name"],
                        "done": 0,
                        "total": total,
                        "elapsed_s": 0,
                    },
                ):
                    return
                chunks, raw_structure = parser.parse_pdf(
                    pdf_path,
                    paper["pdf_info"],
                    paper["sha256"],
                    source_name=paper.get("filename") or "paper.pdf",
                    on_progress=on_progress,
                    is_cancelled=lambda: cancel_ev.is_set() or self.stop.is_set(),
                )
                if cancel_ev.is_set():
                    return
                self._publish_artifacts(
                    job,
                    paper,
                    chunks=chunks,
                    raw_structure=raw_structure,
                    provider="local_vlm",
                    service_url=service_url,
                    backend=backend_label,
                )
                return

            checkpoint_dir = self._vlm_checkpoint_dir(paper["id"], paper["sha256"])
            existing = load_checkpoint_pages(checkpoint_dir, page_infos)
            pending = [idx for idx in range(total) if idx not in existing]
            chunk_size = max(
                1, int(job["settings"].get("vlm_chunk_size") or DEFAULT_VLM_CHUNK_SIZE)
            )
            total_chunks = max(1, (total + chunk_size - 1) // chunk_size)
            elapsed_base = max(0.0, time.time() - float(job.get("started_at") or time.time()))
            started_mono = time.monotonic() - elapsed_base

            if not pending:
                chunks, raw_structure = parser.build_artifacts_from_checkpoint(
                    checkpoint_dir,
                    paper["pdf_info"],
                    paper["sha256"],
                    source_name=paper.get("filename") or "paper.pdf",
                    metadata=job.get("vlm_metadata"),
                    duration_ms=round(elapsed_base * 1000),
                )
                if cancel_ev.is_set():
                    return
                self._publish_artifacts(
                    job,
                    paper,
                    chunks=chunks,
                    raw_structure=raw_structure,
                    provider="local_vlm",
                    service_url=service_url,
                    backend=backend_label,
                )
                clear_checkpoint_dir(self._vlm_checkpoint_root(paper["id"]))
                return

            deferred = [
                int(p)
                for p in (job.get("vlm_deferred_pages") or [])
                if isinstance(p, int) and p in pending
            ]
            last_errors: dict[str, str] = dict(job.get("vlm_last_errors") or {})
            retry_rounds = int(job.get("vlm_retry_rounds") or 0)
            primary_pending = [p for p in pending if p not in deferred]
            in_recovery_sweep = not primary_pending
            batch = (deferred if in_recovery_sweep else primary_pending)[:chunk_size]
            chunk_index = min(total_chunks, (len(existing) // chunk_size) + 1)

            if not self.update(
                job,
                state="parsing",
                progress={
                    "phase": "vlm_parse",
                    "backend": backend_label,
                    "done": len(existing),
                    "total": total,
                    "chunk": chunk_index,
                    "total_chunks": total_chunks,
                    "elapsed_s": int(elapsed_base),
                    **({"resumed": len(existing)} if existing else {}),
                    **(
                        {"detail": f"第 {retry_rounds}/3 轮续跑 {len(batch)} 个待恢复页面…"}
                        if in_recovery_sweep and retry_rounds > 0
                        else {}
                    ),
                },
            ):
                return

            chunk_result = parser.parse_pdf_chunk(
                pdf_path,
                paper["pdf_info"],
                batch,
                checkpoint_dir=checkpoint_dir,
                already_done=len(existing),
                chunk_index=chunk_index,
                total_chunks=total_chunks,
                resumed_count=len(existing),
                max_attempts=4,
                on_progress=on_progress,
                is_cancelled=lambda: cancel_ev.is_set() or self.stop.is_set(),
                started=started_mono,
            )
            if cancel_ev.is_set() or self.stop.is_set():
                return

            done_after = len(existing) + len(chunk_result.newly_parsed)
            if chunk_result.fatal_error:
                prefix = (
                    f"已完成 {done_after}/{total} 页（已断点保存，重试仅续跑剩余页面）；"
                    if done_after > 0
                    else ""
                )
                raise LocalVlmError(f"{prefix}{chunk_result.fatal_error}")

            newly_set = set(chunk_result.newly_parsed)
            remaining_deferred = [p for p in deferred if p not in newly_set]
            for failed_idx, err_text in chunk_result.transient_failures.items():
                if failed_idx not in remaining_deferred:
                    remaining_deferred.append(failed_idx)
                last_errors[str(failed_idx)] = err_text
            for ok_idx in newly_set:
                last_errors.pop(str(ok_idx), None)

            if done_after >= total:
                chunks, raw_structure = parser.build_artifacts_from_checkpoint(
                    checkpoint_dir,
                    paper["pdf_info"],
                    paper["sha256"],
                    source_name=paper.get("filename") or "paper.pdf",
                    metadata=chunk_result.metadata or job.get("vlm_metadata"),
                    duration_ms=round((time.monotonic() - started_mono) * 1000),
                )
                if cancel_ev.is_set():
                    return
                self._publish_artifacts(
                    job,
                    paper,
                    chunks=chunks,
                    raw_structure=raw_structure,
                    provider="local_vlm",
                    service_url=service_url,
                    backend=backend_label,
                )
                clear_checkpoint_dir(self._vlm_checkpoint_root(paper["id"]))
                return

            # Determine remaining work for the next scheduler tick.
            attempted_set = newly_set | set(chunk_result.transient_failures.keys())
            next_primary = [p for p in primary_pending if p not in attempted_set]
            if next_primary:
                cooldown = 6 if chunk_result.throttled else 0
                detail = (
                    f"已完成 {done_after}/{total} 页（已断点保存）；服务端繁忙，{cooldown}s 后继续下一分块…"
                    if cooldown
                    else f"第 {chunk_index}/{total_chunks} 块已完成（{done_after}/{total} 页），准备下一分块…"
                )
                self.update(
                    job,
                    state="parsing",
                    next_poll=time.time() + cooldown,
                    vlm_deferred_pages=remaining_deferred,
                    vlm_retry_rounds=retry_rounds,
                    vlm_last_errors=last_errors,
                    vlm_metadata=chunk_result.metadata or job.get("vlm_metadata"),
                    progress={
                        "phase": "vlm_cooldown" if cooldown else "vlm_parse",
                        "backend": backend_label,
                        "done": done_after,
                        "total": total,
                        "chunk": chunk_index,
                        "total_chunks": total_chunks,
                        "elapsed_s": int(time.monotonic() - started_mono),
                        **({"resumed": len(existing)} if existing else {}),
                        "detail": detail,
                    },
                )
                return

            # All primary pages attempted; check if deferred pages still need recovery passes.
            if remaining_deferred:
                failed_this_tick = set(chunk_result.transient_failures.keys())
                rotated_deferred = [p for p in remaining_deferred if p not in failed_this_tick] + [
                    p for p in remaining_deferred if p in failed_this_tick
                ]
                next_round = retry_rounds + 1
                max_recovery_rounds = 3
                if next_round <= max_recovery_rounds:
                    cooldown = 10 * next_round
                    self.update(
                        job,
                        state="parsing",
                        next_poll=time.time() + cooldown,
                        vlm_deferred_pages=rotated_deferred,
                        vlm_retry_rounds=next_round,
                        vlm_last_errors=last_errors,
                        vlm_metadata=chunk_result.metadata or job.get("vlm_metadata"),
                        progress={
                            "phase": "vlm_cooldown",
                            "backend": backend_label,
                            "done": done_after,
                            "total": total,
                            "chunk": chunk_index,
                            "total_chunks": total_chunks,
                            "elapsed_s": int(time.monotonic() - started_mono),
                            "detail": (
                                f"已完成 {done_after}/{total} 页（已断点保存）；"
                                f"{len(rotated_deferred)} 页遇临时过载，{cooldown}s 后自动第 {next_round}/{max_recovery_rounds} 轮续跑…"
                            ),
                        },
                    )
                    return

                failed_labels = ", ".join(str(p + 1) for p in rotated_deferred[:6])
                if len(rotated_deferred) > 6:
                    failed_labels += f" 等共 {len(rotated_deferred)} 页"
                sample_err = last_errors.get(str(rotated_deferred[0]), "")
                if done_after > 0:
                    raise LocalVlmError(
                        f"已完成 {done_after}/{total} 页（已断点保存），第 {failed_labels} 页多次重试仍受限。"
                        f"可直接点击「重试解析」仅续跑失败页，或在设置中切换模型后重试。最近错误：{sample_err}"
                    )
                raise LocalVlmError(
                    f"第 {failed_labels} 页多次自动重试仍遇到服务端过载/限流。"
                    f"请稍后点击「重试解析」，或在设置中改用其他稳定模型（如 gemini-2.5-flash / gemini-2.5-flash-lite）后重试。"
                    f"最近错误：{sample_err}"
                )
        except LocalVlmCancelled:
            return
        except Exception as error:
            if not cancel_ev.is_set():
                self.update(
                    job, state="error", uncertain=False, progress=None, error=str(error)[:500]
                )
        finally:
            self._clear_cancel(token)

    def _publish_artifacts(
        self,
        job,
        paper,
        *,
        chunks: bytes,
        raw_structure: bytes,
        provider: str,
        service_url: str,
        backend: str,
    ):
        with open_verified_pdf(self.data_root(), paper):
            pass
        blocks = normalize(chunks.decode("utf-8"), paper["pdf_info"])
        structure = json.loads(raw_structure)
        sources = normalize_structure(structure, paper["pdf_info"], paper["sha256"])
        chunk_hash = hashlib.sha256(chunks).hexdigest()
        structure_hash = hashlib.sha256(raw_structure).hexdigest()
        chunk_name = f"metrail-{chunk_hash}.jsonl"
        structure_name = f"structure-{structure['snapshot_id']}.json"
        directory = self.data_root() / paper["id"]
        atomic_write(directory / chunk_name, chunks)
        atomic_write(directory / structure_name, raw_structure)
        atomic_write(directory / "document.json", json.dumps(blocks, ensure_ascii=False).encode())
        self.update(
            job,
            state="ready",
            error=None,
            progress=None,
            previous_ready=None,
            paper_changes={
                "parser_provider": provider,
                "parse_service_url": service_url,
                "parse_artifact": chunk_name,
                "structure_snapshot": structure["snapshot_id"],
                "block_count": len(blocks),
                "source_count": len(sources),
                "parse_provenance": {
                    "protocol": "metrail-source@1",
                    "provider": provider,
                    "source_sha256": paper["sha256"],
                    "artifact_sha256": chunk_hash,
                    "structure_sha256": structure_hash,
                    "structure_file": structure_name,
                    "service_url": service_url,
                    "backend": backend,
                },
            },
        )


_DISPLAY_MATH_WRAPPERS_RE = re.compile(
    r"^(?:\$\$[\s\S]+\$\$|\\\[[\s\S]+\\\]|\\begin\{(?:equation|align|gather|multline|eqnarray)\*?\}[\s\S]+\\end\{(?:equation|align|gather|multline|eqnarray)\*?\})$"
)
_TRAILING_EQ_TAG_RE = re.compile(r"(?:\\qquad|\\quad|\s)+\(\d+(?:\.\d+)?\)\s*$")
_LATEX_CMD_RE = re.compile(r"\\[a-zA-Z]{2,}")
_PROSE_WORD_RE = re.compile(r"\b[a-zA-Z]{4,}\b")


def _looks_like_standalone_equation(text: str) -> bool:
    """Detect pure display-math text blocks when an upstream parser omits block_kind."""
    cleaned = text.strip()
    if len(cleaned) < 5 or len(cleaned) > 1200:
        return False
    if _DISPLAY_MATH_WRAPPERS_RE.match(cleaned):
        return True
    if _TRAILING_EQ_TAG_RE.search(cleaned) and ("=" in cleaned or _LATEX_CMD_RE.search(cleaned)):
        prose_words = [w for w in _PROSE_WORD_RE.findall(cleaned) if not w.startswith("frac")]
        if len(prose_words) <= 10:
            return True
    return False


_SUBSECTION_HEADING_RE = re.compile(r"^\d+\.\d+(?:\.\d+)*\b")
_MAJOR_HEADING_RE = re.compile(
    r"^(?:\d+\s+[A-Z]|Abstract\b|Introduction\b|Related\s+Work|Conclusion|Acknowledgements?|References\b|Appendix\b|摘要|引言|参考文献)",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _reflow_academic_text(text: str, kind: str) -> str:
    if kind in {"equation", "code", "author"}:
        return text.strip()
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00ad", "").strip()
    if not cleaned:
        return ""
    paragraphs = re.split(r"\n{2,}", cleaned)
    out: list[str] = []
    for para in paragraphs:
        p = re.sub(r"([A-Za-z])-\n([a-z])", r"\1\2", para)
        p = re.sub(r"([\u4e00-\u9fff])\n([\u4e00-\u9fff])", r"\1\2", p)
        p = re.sub(r"\s*\n\s*", " ", p)
        p = re.sub(r"[ \t]{2,}", " ", p).strip()
        if p:
            out.append(p)
    return "\n\n".join(out)


def _is_author_block(text: str, page_num: int, order_idx: int) -> bool:
    if page_num != 1 or order_idx > 14:
        return False
    stripped = text.strip()
    if len(stripped) > 260:
        return False
    if _EMAIL_RE.search(stripped):
        return True
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    if 2 <= len(lines) <= 5 and all(len(ln) <= 65 for ln in lines):
        joined_low = stripped.lower()
        if any(
            kw in joined_low
            for kw in (
                "university",
                "institute",
                "laboratory",
                "lab",
                "department",
                "school of",
                "college",
                "academy",
                "center",
                "centre",
                "china",
                "usa",
                "uk",
                "germany",
                "japan",
                "france",
                "canada",
                "大学",
                "学院",
                "研究所",
                "实验室",
            )
        ):
            return True
    return False


def _index_captions_by_number(texts: list[str], *, kind: str = "figure") -> dict[str, str]:
    by_num: dict[str, str] = {}
    for raw in texts:
        reflowed = _reflow_academic_text(raw, "caption")
        if not reflowed:
            continue
        parsed = parse_caption_label(reflowed, kind=kind)
        if parsed:
            num = parsed[0]
            if len(reflowed) > len(by_num.get(num, "")):
                by_num[num] = reflowed
    return by_num


def _extract_chunk_table_caption(chunk_text: str, metadata: dict | None = None) -> str:
    if isinstance(metadata, dict):
        cap = str(metadata.get("caption") or "").strip()
        if cap:
            return cap
    first_para = chunk_text.strip().split("\n\n", 1)[0].strip()
    if first_para and not first_para.lstrip().startswith("|"):
        return first_para
    return ""


def _resolve_page_figures(
    page_idx: int,
    page_obj: dict,
    pdf_figures_by_page: dict[int, list[dict]],
    vlm_caption_texts: list[str],
) -> list[dict]:
    """Prefer pixel-exact PDF native figure crops; enrich captions from VLM when cleaner."""
    fig_cap_inputs = list(vlm_caption_texts) + [
        str(fig.get("caption") or "")
        for fig in (page_obj.get("figures") or [])
        if isinstance(fig, dict)
    ]
    vlm_cap_by_num = _index_captions_by_number(fig_cap_inputs, kind="figure")

    native_figs = pdf_figures_by_page.get(page_idx) or []
    if native_figs:
        resolved: list[dict] = []
        for item in native_figs:
            num = str(item.get("number") or "").lower()
            native_cap = str(item.get("caption") or "").strip()
            vlm_cap = vlm_cap_by_num.get(num, "")
            # Prefer bilingual or longer clean caption without discarding bilingual English subtitle.
            caption = (
                vlm_cap
                if (len(vlm_cap) > len(native_cap) + 12 and "\n" not in native_cap)
                else (native_cap or vlm_cap)
            )
            resolved.append(
                {
                    "id": item["id"],
                    "label": item.get("label") or f"Figure {item.get('number', '')}".strip(),
                    "caption": caption,
                    "bbox": item.get("bbox"),
                    "y_order": float(item.get("bbox", {}).get("y0", 0.0)),
                }
            )
        return resolved

    # Fallback for scanned/image-only PDFs where native figure primitives do not exist:
    # pair VLM figures with caption blocks instead of fabricating "图 1 / 图 2" per page.
    fallback: list[dict] = []
    page_num = page_idx + 1
    unused_caps = [
        _reflow_academic_text(c, "caption")
        for c in vlm_caption_texts
        if parse_caption_label(c, kind="figure") is not None
    ]
    for f_idx, fig in enumerate(page_obj.get("figures") or []):
        if not isinstance(fig, dict):
            continue
        caption = _reflow_academic_text(str(fig.get("caption") or ""), "caption")
        bbox = fig.get("bbox")
        if not caption and not bbox:
            continue
        parsed_cap = parse_caption_label(caption, kind="figure") if caption else None
        if not parsed_cap and unused_caps:
            adopted = unused_caps.pop(0)
            caption = adopted
            parsed_cap = parse_caption_label(adopted, kind="figure")
        elif parsed_cap:
            unused_caps = [
                c
                for c in unused_caps
                if (parse_caption_label(c, kind="figure") or ("", ""))[0] != parsed_cap[0]
            ]
        label = parsed_cap[1] if parsed_cap else f"图 {f_idx + 1}"
        fallback.append(
            {
                "id": str(fig.get("id") or f"p{page_num}-f{f_idx + 1}"),
                "label": label,
                "caption": caption,
                "bbox": bbox,
                "y_order": float(bbox.get("y0", 9999.0)) if isinstance(bbox, dict) else 9999.0,
            }
        )
    return fallback


def _resolve_page_tables(
    page_idx: int,
    page_obj: dict,
    pdf_tables_by_page: dict[int, list[dict]],
    vlm_caption_texts: list[str],
    chunk_table_captions: list[str],
) -> list[dict]:
    """Pair canonical VLM table grids with pixel-exact native PDF rule geometry and captions."""
    native_tbls = pdf_tables_by_page.get(page_idx) or []
    tbl_cap_inputs = (
        list(vlm_caption_texts)
        + list(chunk_table_captions)
        + [str(t.get("caption") or "") for t in native_tbls]
        + [
            str(tbl.get("caption") or "")
            for tbl in (page_obj.get("tables") or [])
            if isinstance(tbl, dict)
        ]
    )
    cap_by_num = _index_captions_by_number(tbl_cap_inputs, kind="table")

    native_by_num: dict[str, int] = {}
    for n_idx, item in enumerate(native_tbls):
        num = str(item.get("number") or "").lower()
        if num and num not in native_by_num:
            native_by_num[num] = n_idx

    used_native: set[int] = set()
    resolved: list[dict] = []
    page_num = page_idx + 1

    for t_idx, tbl in enumerate(page_obj.get("tables") or []):
        if not isinstance(tbl, dict):
            continue
        rows = [
            ["" if cell is None else str(cell) for cell in row]
            for row in (tbl.get("rows") or [])
            if isinstance(row, list)
        ]
        if not rows:
            continue

        chunk_cap = chunk_table_captions[t_idx] if t_idx < len(chunk_table_captions) else ""
        explicit_cap = _reflow_academic_text(str(tbl.get("caption") or chunk_cap or ""), "caption")
        parsed_explicit = parse_caption_label(explicit_cap, kind="table") if explicit_cap else None
        explicit_num = parsed_explicit[0] if parsed_explicit else ""

        matched_idx: int | None = None
        if (
            explicit_num
            and explicit_num in native_by_num
            and native_by_num[explicit_num] not in used_native
        ):
            matched_idx = native_by_num[explicit_num]
        else:
            for n_idx in range(len(native_tbls)):
                if n_idx not in used_native:
                    matched_idx = n_idx
                    break

        native_item: dict | None = None
        if matched_idx is not None:
            used_native.add(matched_idx)
            native_item = native_tbls[matched_idx]

        native_num = str(native_item.get("number") or "").lower() if native_item else ""
        resolved_num = explicit_num or native_num
        caption = (
            cap_by_num.get(resolved_num)
            or explicit_cap
            or (str(native_item.get("caption") or "").strip() if native_item else "")
        )
        bbox = (native_item.get("bbox") if native_item else None) or tbl.get("bbox")
        resolved.append(
            {
                "id": str(
                    tbl.get("id")
                    or (native_item["id"] if native_item else f"p{page_num}-t{t_idx + 1}")
                ),
                "caption": caption,
                "rows": rows,
                "bbox": bbox,
                "y_order": float(bbox.get("y0", 9999.0)) if isinstance(bbox, dict) else 9999.0,
            }
        )

    # Surface any native PDF table detected on the page even if VLM missed its grid.
    for n_idx, item in enumerate(native_tbls):
        if n_idx in used_native:
            continue
        bbox = item.get("bbox")
        resolved.append(
            {
                "id": item["id"],
                "caption": cap_by_num.get(str(item.get("number") or "").lower())
                or str(item.get("caption") or "").strip(),
                "rows": [],
                "bbox": bbox,
                "y_order": float(bbox.get("y0", 9999.0)) if isinstance(bbox, dict) else 9999.0,
            }
        )

    resolved.sort(key=lambda entry: entry["y_order"])
    return resolved


def create_parse_router(*, jobs, get_paper, public, data_root):
    router = APIRouter(prefix="/api/papers/{ident}")

    @router.post("/parse", status_code=202)
    def parse(ident: str, body: ParseRequest):
        try:
            return public(jobs.request(ident, body))
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @router.post("/parse/cancel")
    def cancel_parse(ident: str):
        return public(jobs.cancel(ident))

    @router.get("/parse-result")
    def result(
        ident: str,
        format: Literal[
            "preview", "jsonl", "structure", "materials", "document", "markdown"
        ] = "preview",
    ):
        paper = get_paper(ident)
        has_canonical = (
            paper.get("state") == "ready" and paper.get("parser_provider") in CANONICAL_PROVIDERS
        )
        has_companion = (
            isinstance(paper.get("companion_html"), dict)
            and paper["companion_html"].get("status") == "ready"
        )
        if format == "materials":
            if not has_canonical and not has_companion:
                raise HTTPException(409, "此论文尚无已完成的标准协议解析结果")
            if not has_canonical:
                companion_items = load_or_build_companion_materials(data_root(), paper)
                return {
                    "total": len(companion_items),
                    "items": companion_items,
                    "provenance": {
                        "provider": "arxiv_companion_html",
                        "companion_sha256": paper["companion_html"].get("sha256"),
                    },
                }
        elif not has_canonical:
            raise HTTPException(409, "此论文尚无已完成的标准协议解析结果")
        if format in {"document", "markdown"}:
            try:
                verified = load_verified_parse(data_root(), paper)
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
            try:
                pdf_visuals = extract_pdf_visuals(source_pdf_path(data_root(), ident))
            except Exception:
                pdf_visuals = {"figures": {}, "tables": {}}
            pdf_figures_by_page = pdf_visuals.get("figures") or {}
            pdf_tables_by_page = pdf_visuals.get("tables") or {}

            # Recover semantic block_kind (heading/equation/caption/list_item/...) from chunks.jsonl
            # so already-parsed papers whose structure.json units only stored kind="ocr_block"
            # render with full academic hierarchy immediately without re-parsing.
            kind_by_page_text: dict[tuple[int, str], str] = {}
            chunk_id_by_page_text: dict[tuple[int, str], str] = {}
            chunk_tbl_caps_by_page: dict[int, list[str]] = {}
            for blk in verified.blocks:
                raw_kind = str(blk.get("kind") or "").lower().strip()
                bk = str(blk.get("block_kind") or "").lower().strip()
                txt = str(blk.get("text") or "").strip()
                pg = int(blk.get("page") or 1)
                bid = str(blk.get("id") or "").strip()
                if raw_kind == "table" and txt:
                    chunk_tbl_caps_by_page.setdefault(max(0, pg - 1), []).append(
                        _extract_chunk_table_caption(txt)
                    )
                if bk and txt:
                    kind_by_page_text[(pg, txt)] = bk
                if bid and txt:
                    chunk_id_by_page_text[(pg, txt)] = bid

            page_metas = paper.get("pdf_info", {}).get("pages") or []
            pages_out: list[dict] = []
            total_blocks = 0
            for page_obj in verified.structure.get("pages") or []:
                page_idx = int(page_obj.get("index", 0))
                page_anchors_for_page: list[RectTuple] = [
                    (
                        float(item["bbox"]["x0"]),
                        float(item["bbox"]["y0"]),
                        float(item["bbox"]["x1"]),
                        float(item["bbox"]["y1"]),
                    )
                    for item in (
                        *(pdf_figures_by_page.get(page_idx) or []),
                        *(pdf_tables_by_page.get(page_idx) or []),
                    )
                    if isinstance(item.get("bbox"), dict)
                ]
                page_obj = repair_transposed_structure_page(
                    page_obj, anchor_boxes=page_anchors_for_page or None
                )
                page_num = page_idx + 1
                meta = page_metas[page_idx] if 0 <= page_idx < len(page_metas) else {}
                pw = float(page_obj.get("width") or meta.get("width") or 612.0)
                ph = float(page_obj.get("height") or meta.get("height") or 792.0)

                raw_units: list[dict] = []
                vlm_caption_texts: list[str] = []
                for layer in page_obj.get("text_layers") or []:
                    if not isinstance(layer, dict):
                        continue
                    layer_text = layer.get("text")
                    if not isinstance(layer_text, str):
                        continue
                    for u_idx, unit in enumerate(layer.get("units") or []):
                        if not isinstance(unit, dict):
                            continue
                        start = unit.get("start")
                        end = unit.get("end")
                        if (
                            not isinstance(start, int)
                            or not isinstance(end, int)
                            or not (0 <= start < end <= len(layer_text))
                        ):
                            continue
                        raw_text = layer_text[start:end].strip()
                        if not raw_text:
                            continue
                        raw_kind = str(
                            unit.get("block_kind")
                            or kind_by_page_text.get((page_num, raw_text))
                            or unit.get("kind")
                            or "paragraph"
                        ).lower()
                        if raw_kind in {"ocr_block", "text"}:
                            raw_kind = "paragraph"
                        if raw_kind == "paragraph" and _looks_like_standalone_equation(raw_text):
                            raw_kind = "equation"
                        if (
                            raw_kind == "caption"
                            or parse_caption_label(raw_text, kind="figure") is not None
                            or parse_caption_label(raw_text, kind="table") is not None
                        ):
                            vlm_caption_texts.append(raw_text)
                        raw_units.append(
                            {
                                "id": str(unit.get("id") or f"p{page_num}-b{u_idx + 1}"),
                                "raw_kind": raw_kind,
                                "raw_text": raw_text,
                                "bbox": unit.get("bbox"),
                                "order": len(raw_units),
                            }
                        )

                page_figures = _resolve_page_figures(
                    page_idx, page_obj, pdf_figures_by_page, vlm_caption_texts
                )
                page_tables = _resolve_page_tables(
                    page_idx,
                    page_obj,
                    pdf_tables_by_page,
                    vlm_caption_texts,
                    chunk_tbl_caps_by_page.get(page_idx, []),
                )
                figure_nums_on_page = {
                    parsed_lbl[0]
                    for fig in page_figures
                    for parsed_lbl in [parse_caption_label(fig.get("caption") or "", kind="figure")]
                    if parsed_lbl is not None
                }
                table_nums_on_page = {
                    parsed_lbl[0]
                    for tbl in page_tables
                    for parsed_lbl in [parse_caption_label(tbl.get("caption") or "", kind="table")]
                    if parsed_lbl is not None
                }

                page_blocks: list[dict] = []
                seen_title = False
                for entry in raw_units:
                    kind = entry["raw_kind"]
                    raw_text = entry["raw_text"]
                    # Skip duplicate caption text blocks if the structured figure/table card already carries that caption.
                    if figure_nums_on_page:
                        cm = parse_caption_label(raw_text, kind="figure")
                        if (
                            cm
                            and cm[0] in figure_nums_on_page
                            and (kind == "caption" or ":" in raw_text[:20] or "." in raw_text[:20])
                        ):
                            continue
                    if table_nums_on_page:
                        tm = parse_caption_label(raw_text, kind="table")
                        if (
                            tm
                            and tm[0] in table_nums_on_page
                            and (kind == "caption" or ":" in raw_text[:20] or "." in raw_text[:20])
                        ):
                            continue
                    if kind == "paragraph" and _is_author_block(raw_text, page_num, entry["order"]):
                        kind = "author"
                    text = _reflow_academic_text(raw_text, kind)
                    if not text:
                        continue
                    heading_level: int | None = None
                    if kind == "heading":
                        if page_num == 1 and not seen_title and entry["order"] <= 2:
                            heading_level = 1
                            seen_title = True
                        elif _SUBSECTION_HEADING_RE.match(text):
                            heading_level = 3
                        elif _MAJOR_HEADING_RE.match(text):
                            heading_level = 2
                        else:
                            heading_level = 2 if len(text) < 60 else 3
                    bbox = entry["bbox"]
                    page_blocks.append(
                        {
                            "id": entry["id"],
                            "override_id": chunk_id_by_page_text.get((page_num, raw_text))
                            or entry["id"],
                            "kind": kind,
                            "heading_level": heading_level,
                            "text": text,
                            "bbox": bbox,
                            "y_order": float(bbox.get("y0", 9999.0))
                            if isinstance(bbox, dict)
                            else 9999.0,
                        }
                    )

                total_blocks += len(page_blocks)
                pages_out.append(
                    {
                        "index": page_idx,
                        "page": page_num,
                        "width": pw,
                        "height": ph,
                        "blocks": page_blocks,
                        "tables": page_tables,
                        "figures": page_figures,
                    }
                )
            pages_out.sort(key=lambda p: p["index"])
            if format == "document":
                return {
                    "title": paper.get("title") or paper.get("filename") or ident,
                    "page_count": len(pages_out),
                    "total_blocks": total_blocks,
                    "provenance": verified.provenance,
                    "pages": pages_out,
                }
            md_lines: list[str] = [f"# {paper.get('title') or paper.get('filename') or ident}", ""]
            for p_entry in pages_out:
                md_lines.append(f"<!-- Page {p_entry['page']} -->")
                md_lines.append("")
                for blk in p_entry["blocks"]:
                    kind = blk["kind"]
                    txt = blk["text"]
                    if kind == "heading":
                        lvl = blk.get("heading_level") or 2
                        md_lines.append(f"{'#' * max(1, min(4, lvl))} {txt}")
                    elif kind == "equation":
                        stripped = txt.strip()
                        if stripped.startswith("$$") and stripped.endswith("$$"):
                            md_lines.append(stripped)
                        else:
                            md_lines.append(f"$$\n{stripped.strip('$')}\n$$")
                    elif kind == "list_item":
                        md_lines.append(txt if txt.startswith(("-", "*", "•")) else f"- {txt}")
                    elif kind == "code":
                        md_lines.append(f"```\n{txt}\n```")
                    elif kind in {"caption", "footnote"}:
                        md_lines.append(f"> {txt}")
                    else:
                        md_lines.append(txt)
                    md_lines.append("")
                for tbl in p_entry["tables"]:
                    if tbl["caption"]:
                        md_lines.append(f"**{tbl['caption']}**")
                        md_lines.append("")
                    rows = tbl["rows"]
                    ncols = max((len(r) for r in rows), default=0)
                    if ncols:

                        def _md_row(r: list[str]) -> str:
                            padded = r + [""] * (ncols - len(r))
                            return (
                                "| "
                                + " | ".join(
                                    c.replace("\n", " ").replace("|", "\\|") for c in padded
                                )
                                + " |"
                            )

                        md_lines.append(_md_row(rows[0]))
                        md_lines.append("| " + " | ".join("---" for _ in range(ncols)) + " |")
                        for body_row in rows[1:]:
                            md_lines.append(_md_row(body_row))
                        md_lines.append("")
                for fig in p_entry["figures"]:
                    if fig["caption"]:
                        md_lines.append(f"> [图] {fig['caption']}")
                        md_lines.append("")
            md_bytes = "\n".join(md_lines).encode("utf-8")
            return Response(
                md_bytes,
                media_type="text/markdown; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{ident}-parsed.md"'},
            )
        if format == "materials":
            try:
                verified = load_verified_parse(data_root(), paper)
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
            try:
                pdf_visuals = extract_pdf_visuals(source_pdf_path(data_root(), ident))
            except Exception:
                pdf_visuals = {"figures": {}, "tables": {}}
            pdf_figures_by_page = pdf_visuals.get("figures") or {}
            pdf_tables_by_page = pdf_visuals.get("tables") or {}

            captions_by_page: dict[int, list[str]] = {}
            chunk_tbl_caps_by_page: dict[int, list[str]] = {}
            for blk in verified.blocks:
                raw_kind = str(blk.get("kind") or "").lower().strip()
                txt = str(blk.get("text") or "").strip()
                pg_idx = max(0, int(blk.get("page") or 1) - 1)
                if raw_kind == "table" and txt:
                    chunk_tbl_caps_by_page.setdefault(pg_idx, []).append(
                        _extract_chunk_table_caption(txt)
                    )
                elif txt and (
                    str(blk.get("block_kind") or "").lower() == "caption"
                    or parse_caption_label(txt, kind="figure") is not None
                    or parse_caption_label(txt, kind="table") is not None
                ):
                    captions_by_page.setdefault(pg_idx, []).append(txt)

            page_metas = paper.get("pdf_info", {}).get("pages") or []
            items: list[dict] = []
            seen_keys: set[tuple] = set()
            structured_pages_by_kind: set[tuple[str, int]] = set()
            for page_obj in verified.structure.get("pages") or []:
                page_idx = int(page_obj.get("index", 0))
                page_anchors_for_page: list[RectTuple] = [
                    (
                        float(item["bbox"]["x0"]),
                        float(item["bbox"]["y0"]),
                        float(item["bbox"]["x1"]),
                        float(item["bbox"]["y1"]),
                    )
                    for item in (
                        *(pdf_figures_by_page.get(page_idx) or []),
                        *(pdf_tables_by_page.get(page_idx) or []),
                    )
                    if isinstance(item.get("bbox"), dict)
                ]
                page_obj = repair_transposed_structure_page(
                    page_obj, anchor_boxes=page_anchors_for_page or None
                )
                page_num = page_idx + 1
                meta = page_metas[page_idx] if 0 <= page_idx < len(page_metas) else {}
                pw = float(page_obj.get("width") or meta.get("width") or 612.0)
                ph = float(page_obj.get("height") or meta.get("height") or 792.0)
                resolved_figs = _resolve_page_figures(
                    page_idx, page_obj, pdf_figures_by_page, captions_by_page.get(page_idx, [])
                )
                for idx, fig in enumerate(resolved_figs):
                    caption = str(fig.get("caption") or "").strip()
                    bbox = fig.get("bbox")
                    key = ("figure", page_num, caption[:80] or str(fig.get("id")))
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    structured_pages_by_kind.add(("figure", page_num))
                    items.append(
                        {
                            "id": str(fig.get("id") or f"p{page_num}-fig-{idx + 1}"),
                            "kind": "figure",
                            "label": str(fig.get("label") or "").strip(),
                            "page": page_num,
                            "page_width": pw,
                            "page_height": ph,
                            "bbox": bbox,
                            "caption": caption,
                            "text": caption or str(fig.get("label") or f"Figure {idx + 1}"),
                        }
                    )
                resolved_tbls = _resolve_page_tables(
                    page_idx,
                    page_obj,
                    pdf_tables_by_page,
                    captions_by_page.get(page_idx, []),
                    chunk_tbl_caps_by_page.get(page_idx, []),
                )
                for idx, tbl in enumerate(resolved_tbls):
                    caption = str(tbl.get("caption") or "").strip()
                    clean_rows = tbl.get("rows") or []
                    key = ("table", page_num, caption[:80] or str(tbl.get("id")), len(clean_rows))
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    structured_pages_by_kind.add(("table", page_num))
                    items.append(
                        {
                            "id": str(tbl.get("id") or f"p{page_num}-tbl-{idx + 1}"),
                            "kind": "table",
                            "page": page_num,
                            "page_width": pw,
                            "page_height": ph,
                            "bbox": tbl.get("bbox"),
                            "caption": caption,
                            "rows": clean_rows[:60],
                            "total_rows": len(clean_rows),
                            "text": caption or "\n".join(" | ".join(r) for r in clean_rows[:6]),
                        }
                    )
            for block in verified.blocks:
                raw_kind = str(block.get("kind") or "").lower()
                block_kind = str(block.get("block_kind") or "").lower()
                text = str(block.get("text") or "").strip()
                if not text:
                    continue
                if raw_kind in {"equation", "formula", "math"} or block_kind in {
                    "equation",
                    "formula",
                    "math",
                }:
                    kind = "equation"
                elif raw_kind in {"figure", "table"}:
                    kind = raw_kind
                elif raw_kind == "text" and _looks_like_standalone_equation(text):
                    kind = "equation"
                else:
                    continue
                page_num = int(block.get("page") or 1)
                # Canonical structure.json / native PDF geometry is the single source of truth
                # for figures and tables when present on that page; only fall back to raw chunks
                # if no structured entry exists for that (kind, page).
                if kind in {"figure", "table"} and (kind, page_num) in structured_pages_by_kind:
                    continue
                page_idx = max(0, page_num - 1)
                meta = page_metas[page_idx] if 0 <= page_idx < len(page_metas) else {}
                pw = float(meta.get("width") or 612.0)
                ph = float(meta.get("height") or 792.0)
                key = (kind, page_num, text[:80])
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                items.append(
                    {
                        "id": str(block.get("id") or f"p{page_num}-{kind}-{len(items) + 1}"),
                        "kind": kind,
                        "page": page_num,
                        "page_width": pw,
                        "page_height": ph,
                        "bbox": block.get("bbox"),
                        "caption": text if kind != "equation" else "",
                        "text": text[:2000],
                    }
                )
            if has_companion:
                companion_items = load_or_build_companion_materials(data_root(), paper)
                if companion_items:
                    items = merge_canonical_and_companion_materials(items, companion_items)
            items.sort(
                key=lambda item: (
                    item["page"],
                    float((item.get("bbox") or {}).get("y0", 9999.0))
                    if isinstance(item.get("bbox"), dict)
                    else 9999.0,
                    item["id"],
                )
            )
            return {"total": len(items), "items": items, "provenance": verified.provenance}

        provenance = paper["parse_provenance"]
        name = provenance["structure_file"] if format == "structure" else paper["parse_artifact"]
        if not re.fullmatch(r"(?:structure|metrail)-[a-f0-9]{64}\.(?:json|jsonl)", name):
            raise HTTPException(409, "解析结果文件名无效")
        path = data_root() / ident / name
        try:
            with open_verified_pdf(data_root(), paper):
                pass
            if path.is_symlink() or not 0 < path.stat().st_size <= MAX_RESULT_BYTES:
                raise ValueError("解析产物不是有效的本地文件")
            with path.open("rb") as stream:
                raw = stream.read(MAX_RESULT_BYTES + 1)
            if len(raw) > MAX_RESULT_BYTES:
                raise ValueError("解析产物超过大小限制")
        except (OSError, ValueError) as error:
            raise HTTPException(409, "原文或解析产物无法核验，请检查本地文件") from error
        digest = provenance["structure_sha256" if format == "structure" else "artifact_sha256"]
        if hashlib.sha256(raw).hexdigest() != digest:
            raise HTTPException(409, "解析产物已改变，请核对保留的结果")
        if format != "preview":
            return Response(
                raw,
                media_type="application/json" if format == "structure" else "application/x-ndjson",
                headers={"Content-Disposition": f'attachment; filename="{name}"'},
            )
        blocks = normalize(raw.decode(), paper["pdf_info"])
        return {
            "total": len(blocks),
            "blocks": [{**block, "text": block["text"][:2000]} for block in blocks[:100]],
            "provenance": provenance,
        }

    return router
