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

from xuntu.core import paper_records
from xuntu.core.ai_provider import AIProviderError, ModelConnection, resolve_role_model_config
from xuntu.core.paper_types import PaperRecord
from xuntu.core.source_pdf import open_verified_pdf, source_pdf_path
from xuntu.parsing.arxiv_companion import load_or_build_companion_materials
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
from xuntu.parsing.parse_artifacts import CANONICAL_PROVIDERS
from xuntu.parsing.parse_result import (
    document_markdown,
    document_pages,
    material_items,
    read_finished_parse,
)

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

    def _is_local_only_paper(self, paper: PaperRecord) -> bool:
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
        resolved_vlm: ModelConnection | None = None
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
            if (found := paper_records.load(db, ident)) is None:
                raise HTTPException(404, "论文不存在")
            paper = found
            state = paper.get("state") or "imported"  # one that does not read: as never parsed
            row = db.execute("SELECT payload FROM parse_jobs WHERE paper_id=?", (ident,)).fetchone()
            previous = json.loads(row[0]) if row else None
            if previous and previous["state"] in {"queued", "uploading", "parsing"}:
                return paper
            if state == "ready" and not body.force:
                return paper
            if state not in {"imported", "error", "cancelled", "ready"}:
                raise HTTPException(409, "已有其他解析任务，请先处理原任务")
            if state == "error" and not body.retry and not body.force:
                raise HTTPException(409, "解析失败，请明确选择重试")
            if (
                state == "error"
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
                service_url = resolved_vlm.base_url or f"pydantic-ai:{resolved_vlm.provider}"
            else:
                service_url = "xuntu-cloud"
            previous_ready = (
                {
                    "state": "ready",
                    "parser_provider": paper.get("parser_provider"),
                    "parse_service_url": paper.get("parse_service_url"),
                    "remote_id": paper.get("remote_id"),
                }
                if state == "ready"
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
                {
                    "state": "queued",
                    "parser_provider": mode,
                    "error": None,
                    "remote_id": None,
                    "updated_at": now,
                    "parse_uncertain": False,
                    "parse_service_url": service_url,
                    "parse_progress": None,
                }
            )
            db.execute(
                "INSERT INTO parse_jobs VALUES (?,?) ON CONFLICT(paper_id) DO UPDATE SET payload=excluded.payload",
                (ident, json.dumps(job)),
            )
            paper_records.save(db, paper)
        return paper

    def cancel(self, ident: str):
        token_to_cancel: str | None = None
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            paper = paper_records.load(db, ident)
            if paper is None:
                raise HTTPException(404, "论文不存在")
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
                    {
                        "state": "ready",
                        "parser_provider": previous_ready.get("parser_provider"),
                        "parse_service_url": previous_ready.get("parse_service_url"),
                        "remote_id": previous_ready.get("remote_id"),
                    }
                )
            else:
                paper["state"] = "cancelled"
            paper.update(
                {
                    "error": None,
                    "parse_uncertain": False,
                    "parse_progress": None,
                    "updated_at": time.time(),
                }
            )
            db.execute(
                "UPDATE parse_jobs SET payload=? WHERE paper_id=?",
                (json.dumps(current), ident),
            )
            paper_records.save(db, paper)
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
            paper = paper_records.load(db, job["paper_id"])
            if not current or current["token"] != job["token"] or paper is None:
                return False
            current.update(changes)
            paper.update(
                {
                    "state": current["state"],
                    "error": current.get("error"),
                    "remote_id": current.get("remote_id"),
                    "parse_uncertain": current.get("uncertain", False),
                    "parse_progress": current.get("progress"),
                    "updated_at": time.time(),
                }
            )
            paper.update(paper_changes)
            db.execute(
                "UPDATE parse_jobs SET payload=? WHERE paper_id=?",
                (json.dumps(current), job["paper_id"]),
            )
            paper_records.save(db, paper)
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
            backend_label = f"{vlm_cfg.provider}:{vlm_cfg.model_name}"
            service_url = vlm_cfg.base_url or f"pydantic-ai:{vlm_cfg.provider}"

            def on_progress(progress: dict) -> None:
                self.update(job, progress=progress)

            # Backward-compatible path for simple/mock parsers without chunked checkpoint API.
            if not hasattr(parser, "parse_pdf_chunk"):
                if not self.update(
                    job,
                    state="parsing",
                    progress={
                        "phase": "vlm_parse",
                        "backend": vlm_cfg.model_name,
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
                raise LocalVlmError(
                    f"已完成 {done_after}/{total} 页（已断点保存，重试仅续跑剩余页面）；{chunk_result.fatal_error}"
                    if done_after > 0
                    else chunk_result.fatal_error
                )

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
        if format in {"document", "markdown", "materials"}:
            try:
                verified, visuals = read_finished_parse(data_root(), paper)
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
            if format == "materials":
                companion = (
                    load_or_build_companion_materials(data_root(), paper) if has_companion else []
                )
                items = material_items(paper, verified, visuals, companion)
                return {"total": len(items), "items": items, "provenance": verified.provenance}
            pages = document_pages(paper, verified, visuals)
            title = paper.get("title") or paper.get("filename") or ident
            if format == "document":
                return {
                    "title": title,
                    "page_count": len(pages),
                    "total_blocks": sum(len(page["blocks"]) for page in pages),
                    "provenance": verified.provenance,
                    "pages": pages,
                }
            return Response(
                document_markdown(title, pages).encode("utf-8"),
                media_type="text/markdown; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{ident}-parsed.md"'},
            )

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
