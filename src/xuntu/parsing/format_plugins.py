"""Pluggable document format contract and single-source-of-truth registry.

To add a new document format (e.g. reStructuredText, Org, Jupyter Notebook),
implement a parser returning a `web-snapshot@1` dict and call
`register_format_plugin(...)`. Routes, settings, file-upload routing,
MIME resolution, and frontend format UI automatically discover it with zero
additional hardcoding.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from xuntu.parsing.archive_formats import (
    MAX_ARCHIVE_UPLOAD_BYTES,
    parse_docx_snapshot,
    parse_epub_snapshot,
)
from xuntu.parsing.latex_parser import parse_latex_snapshot
from xuntu.parsing.web_snapshot import (
    MAX_HTML_BYTES,
    WebSnapshotError,
    parse_html_snapshot,
    parse_markdown_snapshot,
)


def decode_text_bytes(raw: bytes) -> str:
    """Decode uploaded text files with UTF-8 -> GB18030 -> replacement fallback."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw.decode("gb18030")
        except UnicodeDecodeError:
            return raw.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class FormatPlugin:
    id: str
    name: str
    badge: str
    description: str
    extensions: tuple[str, ...]
    mime_types: tuple[str, ...]
    default_enabled: bool
    parse: Callable[..., dict[str, Any]]
    is_binary: bool = False
    supports_paste: bool = True
    max_bytes: int = MAX_HTML_BYTES
    paste_placeholder: str = ""

    def parse_bytes(
        self,
        raw: bytes,
        *,
        origin_url: str = "",
        title_override: str = "",
        filename: str = "",
        assets_out: dict[str, bytes] | None = None,
    ) -> dict[str, Any]:
        """Unified entry point for raw uploaded bytes (polymorphic across binary & text plugins)."""
        if self.is_binary:
            return self.parse(
                raw,
                origin_url=origin_url,
                title_override=title_override,
                filename=filename,
                assets_out=assets_out,
            )
        return self.parse(
            decode_text_bytes(raw),
            origin_url=origin_url,
            title_override=title_override,
            filename=filename,
        )

    def parse_text(
        self,
        text: str,
        *,
        origin_url: str = "",
        title_override: str = "",
        filename: str = "",
    ) -> dict[str, Any]:
        """Unified entry point for pasted/fetched text payloads."""
        if not self.supports_paste or self.is_binary:
            raise WebSnapshotError(f"格式「{self.name}」为二进制文件，请通过文件上传导入")
        return self.parse(
            text,
            origin_url=origin_url,
            title_override=title_override,
            filename=filename,
        )

    def primary_extension(self) -> str:
        return self.extensions[0].lstrip(".") if self.extensions else "txt"

    def public_info(self, *, enabled: bool) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "badge": self.badge,
            "description": self.description,
            "extensions": list(self.extensions),
            "mime_types": list(self.mime_types),
            "default_enabled": self.default_enabled,
            "is_binary": self.is_binary,
            "supports_paste": self.supports_paste,
            "paste_placeholder": self.paste_placeholder,
            "enabled": enabled,
        }


def _strip_yaml_frontmatter(text: str) -> tuple[str, str]:
    """Strip leading YAML frontmatter and return (detected_title, remaining_text)."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.startswith("---\n"):
        return "", normalized
    end_idx = normalized.find("\n---", 4)
    if end_idx == -1:
        return "", normalized
    tail_after = normalized[end_idx + 4 :]
    if tail_after and not tail_after.startswith("\n"):
        return "", normalized
    header = normalized[4:end_idx]
    title = ""
    for line in header.split("\n"):
        m = re.match(r"^\s*title\s*:\s*(.+?)\s*$", line, re.IGNORECASE)
        if m:
            raw = m.group(1).strip()
            if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {'"', "'"}:
                raw = raw[1:-1].strip()
            title = raw
            break
    return title, tail_after.lstrip("\n")


def parse_enhanced_markdown_snapshot(
    markdown_text: str, *, origin_url: str = "", title_override: str = "", filename: str = ""
) -> dict[str, Any]:
    """Markdown plugin: strips optional YAML frontmatter and delegates to parse_markdown_snapshot."""
    fm_title, body = _strip_yaml_frontmatter(markdown_text)
    effective_title = (
        title_override.strip() or fm_title or (Path(filename).stem if filename else "")
    )
    snap = parse_markdown_snapshot(body, origin_url=origin_url, title_override=effective_title)
    snap["source_format"] = "markdown"
    return snap


def _parse_html_plugin(
    html_text: str, *, origin_url: str = "", title_override: str = "", filename: str = ""
) -> dict[str, Any]:
    effective_title = title_override.strip() or (Path(filename).stem if filename else "")
    snap = parse_html_snapshot(html_text, origin_url=origin_url, title_override=effective_title)
    snap["source_format"] = "html"
    return snap


# ---------------------------------------------------------------------------
# Plugin Registry
# ---------------------------------------------------------------------------

_REGISTRY: dict[str, FormatPlugin] = {}


def register_format_plugin(plugin: FormatPlugin) -> None:
    _REGISTRY[plugin.id] = plugin


def get_format_plugin(plugin_id: str) -> FormatPlugin | None:
    return _REGISTRY.get(plugin_id)


def all_format_plugin_ids() -> list[str]:
    return list(_REGISTRY.keys())


def default_enabled_format_plugin_ids() -> list[str]:
    return [plugin.id for plugin in _REGISTRY.values() if plugin.default_enabled]


def list_format_plugins(enabled_ids: list[str] | set[str] | None = None) -> list[dict[str, Any]]:
    enabled_set = (
        set(default_enabled_format_plugin_ids()) if enabled_ids is None else set(enabled_ids)
    )
    return [plugin.public_info(enabled=plugin.id in enabled_set) for plugin in _REGISTRY.values()]


def resolve_plugin_for_filename(filename: str) -> FormatPlugin | None:
    suffix = Path(filename or "").suffix.lower()
    if not suffix:
        return None
    for plugin in _REGISTRY.values():
        if suffix in plugin.extensions:
            return plugin
    return None


def resolve_plugin_for_mime(mime_type: str, *, fallback_id: str = "html") -> FormatPlugin | None:
    cleaned = (mime_type or "").split(";", 1)[0].strip().lower()
    if cleaned:
        for plugin in _REGISTRY.values():
            if cleaned in plugin.mime_types:
                return plugin
    return _REGISTRY.get(fallback_id)


def enabled_accept_extensions(enabled_ids: list[str] | set[str] | None = None) -> list[str]:
    enabled_set = (
        set(default_enabled_format_plugin_ids()) if enabled_ids is None else set(enabled_ids)
    )
    exts: list[str] = []
    for plugin in _REGISTRY.values():
        if plugin.id in enabled_set:
            for ext in plugin.extensions:
                if ext not in exts:
                    exts.append(ext)
    return exts


# Built-in toggleable format plugins
register_format_plugin(
    FormatPlugin(
        id="markdown",
        name="Markdown 文档",
        badge="MD",
        description="支持 YAML Frontmatter、GFM 表格、代码块与 LaTeX 数学公式（$...$ / $$...$$）。",
        extensions=(".md", ".markdown", ".txt"),
        mime_types=("text/markdown", "text/plain"),
        default_enabled=True,
        parse=parse_enhanced_markdown_snapshot,
        paste_placeholder="# 文章标题\n\n粘贴 Markdown 笔记、技术博客或含 $...$ 公式的正文…",
    )
)
register_format_plugin(
    FormatPlugin(
        id="latex",
        name="LaTeX 学术源码",
        badge="TEX",
        description="解析 .tex 章节结构、摘要、公式环境（equation/align）、表格、图表题注与引用。",
        extensions=(".tex",),
        mime_types=("application/x-tex", "text/x-tex"),
        default_enabled=True,
        parse=parse_latex_snapshot,
        paste_placeholder="\\title{Paper Title}\n\\section{Introduction}\n粘贴 LaTeX 源码…",
    )
)
register_format_plugin(
    FormatPlugin(
        id="html",
        name="本地 HTML 网页",
        badge="HTML",
        description="零信任净化本地保存的 .html/.htm 网页文章，提取正文、代码块、表格与配图。",
        extensions=(".html", ".htm"),
        mime_types=("text/html", "application/xhtml+xml"),
        default_enabled=True,
        parse=_parse_html_plugin,
        paste_placeholder="<article><h1>文章标题</h1><p>粘贴 HTML 正文源码…</p></article>",
    )
)
register_format_plugin(
    FormatPlugin(
        id="epub",
        name="EPUB 电子书",
        badge="EPUB",
        description="按阅读目录（OPF Spine）解析 .epub 章节正文、表格与内嵌插图，离线归档并支持图谱梳理。",
        extensions=(".epub",),
        mime_types=("application/epub+zip",),
        default_enabled=True,
        parse=parse_epub_snapshot,
        is_binary=True,
        supports_paste=False,
        max_bytes=MAX_ARCHIVE_UPLOAD_BYTES,
    )
)
register_format_plugin(
    FormatPlugin(
        id="docx",
        name="Word 文档 (.docx)",
        badge="DOCX",
        description="解析 .docx 标题大纲、段落、列表、表格、Office 数学公式（OMML→LaTeX）与内嵌插图。",
        extensions=(".docx",),
        mime_types=("application/vnd.openxmlformats-officedocument.wordprocessingml.document",),
        default_enabled=True,
        parse=parse_docx_snapshot,
        is_binary=True,
        supports_paste=False,
        max_bytes=MAX_ARCHIVE_UPLOAD_BYTES,
    )
)
