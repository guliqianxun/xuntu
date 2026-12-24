"""Local immutable web article & Markdown snapshot ingestion (web-snapshot@1).

Security boundaries:
- SSRF protection: resolves target hostnames and blocks loopback, private,
  link-local, multicast, reserved, unspecified, and IPv4-mapped private ranges
  on every request and redirect hop.
- Zero-trust AST: strips scripts, iframes, styles, event handlers, and chrome,
  emitting a deterministic sequence of typed WebBlock dictionaries whose
  canonical JSON SHA-256 locks the immutable snapshot identity.
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import ipaddress
import json
import mimetypes
import re
import socket
import sys
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from xuntu.core.paper_types import PaperRecord

SCHEMA_VERSION = "web-snapshot@1"
MAX_HTML_BYTES = 8 * 1024 * 1024
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGES_PER_SNAPSHOT = 24
MAX_REDIRECTS = 5
REQUEST_TIMEOUT_SECONDS = 15
USER_AGENT = "xuntu-web-snapshot/0.2 (+local-research-workbench)"

ALLOWED_IMAGE_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


class WebSnapshotError(ValueError):
    """Raised when a web URL, HTML, or Markdown input cannot be safely archived."""


class SSRFBlockedError(WebSnapshotError):
    """Raised when a URL resolves to a disallowed private, loopback, or metadata IP."""


FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
LOCAL_ONLY_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home.arpa")


def _is_public_ip(raw_ip: str, *, allow_fake_ip: bool = False) -> bool:
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if allow_fake_ip and isinstance(addr, ipaddress.IPv4Address) and addr in FAKE_IP_NETWORK:
        return True
    return addr.is_global and not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def validate_public_url_target(url: str) -> tuple[str, str, list[str], bool]:
    """Validate an http(s) URL and return `(cleaned_url, hostname, validated_ips, used_fake_ip)`."""
    cleaned = url.strip()
    if not cleaned or any(ord(ch) < 32 or ch.isspace() for ch in cleaned):
        raise WebSnapshotError("请输入有效的 HTTP(S) 网页地址")
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise WebSnapshotError("仅支持 http:// 或 https:// 网页地址")
    if parsed.username or parsed.password:
        raise WebSnapshotError("网页地址不能包含账号或密码")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as error:
        raise WebSnapshotError("网页地址端口无效") from error

    host = parsed.hostname.strip().lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain"} or any(
        host.endswith(suffix) for suffix in LOCAL_ONLY_SUFFIXES
    ):
        raise SSRFBlockedError("安全边界拦截：禁止抓取本机或局域网地址")

    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        if not _is_public_ip(str(literal), allow_fake_ip=False):
            raise SSRFBlockedError("安全边界拦截：禁止抓取私网、环回或元数据 IP 地址")
        canonical = str(literal)
        return cleaned, canonical, [canonical], False

    if "." not in host:
        raise SSRFBlockedError("安全边界拦截：禁止抓取无公网域名的内网主机名")

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise WebSnapshotError(f"无法解析目标域名：{host}") from error
    if not infos:
        raise WebSnapshotError(f"目标域名无可用地址：{host}")

    validated_ips: list[str] = []
    used_fake_ip = False
    for info in infos:
        ip_str = str(info[4][0])
        # Allow RFC 2544 198.18.0.0/15 only for public FQDNs so local TUN/Fake-IP
        # proxies (Clash/Mihomo/Sing-box) work while real loopback/LAN/metadata remain blocked.
        if not _is_public_ip(ip_str, allow_fake_ip=True):
            raise SSRFBlockedError("安全边界拦截：目标域名解析到非公网 IP 地址")
        addr = ipaddress.ip_address(ip_str)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if isinstance(addr, ipaddress.IPv4Address) and addr in FAKE_IP_NETWORK:
            used_fake_ip = True
        canonical_ip = str(addr)
        if canonical_ip not in validated_ips:
            validated_ips.append(canonical_ip)
    return cleaned, host, validated_ips, used_fake_ip


def validate_public_url(url: str) -> str:
    """Validate an http(s) URL and verify every resolved IP is globally routable."""
    return validate_public_url_target(url)[0]


def _decompress_stream(
    raw: bytes,
    wbits: int,
    max_bytes: int,
    error_cls: type[Exception],
    label: str,
) -> bytes:
    if max_bytes < 0:
        raise error_cls(f"{label}解压后体积超过限制")
    decomp = zlib.decompressobj(wbits)
    chunks: list[bytes] = []
    total_out = 0
    offset = 0
    raw_len = len(raw)
    while offset < raw_len:
        pending = raw[offset : offset + 65536]
        offset += 65536
        while pending:
            budget = max_bytes + 1 - total_out
            if budget <= 0:
                raise error_cls(f"{label}解压后体积超过限制")
            out = decomp.decompress(pending, budget)
            if out:
                total_out += len(out)
                if total_out > max_bytes:
                    raise error_cls(f"{label}解压后体积超过限制")
                chunks.append(out)
            if decomp.unconsumed_tail:
                if total_out >= max_bytes or not out:
                    raise error_cls(f"{label}解压后体积超过限制")
                pending = decomp.unconsumed_tail
            elif decomp.eof and decomp.unused_data and wbits == 16 + zlib.MAX_WBITS:
                tail_flush = decomp.flush()
                if tail_flush:
                    total_out += len(tail_flush)
                    if total_out > max_bytes:
                        raise error_cls(f"{label}解压后体积超过限制")
                    chunks.append(tail_flush)
                pending = decomp.unused_data
                decomp = zlib.decompressobj(wbits)
            else:
                pending = b""
    tail = decomp.flush()
    if tail:
        total_out += len(tail)
        if total_out > max_bytes:
            raise error_cls(f"{label}解压后体积超过限制")
        chunks.append(tail)
    return b"".join(chunks)


def decompress_bounded(
    raw: bytes,
    encoding: str,
    max_bytes: int,
    error_cls: type[Exception] = WebSnapshotError,
    label: str = "网页",
) -> bytes:
    """Decompress gzip/deflate HTTP payloads in bounded 64 KiB slices to prevent zip-bomb OOM."""
    enc = (encoding or "").strip().lower()
    if enc in {"gzip", "x-gzip"}:
        try:
            return _decompress_stream(raw, 16 + zlib.MAX_WBITS, max_bytes, error_cls, label)
        except zlib.error as exc:
            raise error_cls(f"{label}内容解压失败") from exc
    if enc == "deflate":
        try:
            return _decompress_stream(raw, zlib.MAX_WBITS, max_bytes, error_cls, label)
        except zlib.error:
            try:
                return _decompress_stream(raw, -zlib.MAX_WBITS, max_bytes, error_cls, label)
            except zlib.error as exc:
                raise error_cls(f"{label}内容解压失败") from exc
    if len(raw) > max_bytes:
        raise error_cls(f"{label}解压后体积超过限制")
    return raw


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _connect_pinned_ip(
    pinned_ip: str,
    port: int,
    timeout: float | object,
    source_address: tuple[str, int] | None,
) -> socket.socket:
    addr = ipaddress.ip_address(pinned_ip)
    af = socket.AF_INET6 if isinstance(addr, ipaddress.IPv6Address) else socket.AF_INET
    sa: tuple[Any, ...] = (str(addr), port, 0, 0) if af == socket.AF_INET6 else (str(addr), port)
    sock = socket.socket(af, socket.SOCK_STREAM)
    try:
        if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT and timeout is not None:  # type: ignore[attr-defined]
            sock.settimeout(float(timeout))  # type: ignore[arg-type]
        if source_address is not None:
            sock.bind(source_address)
        sock.connect(sa)
        return sock
    except BaseException:
        sock.close()
        raise


def build_pinned_opener(hostname: str, pinned_ip: str | None) -> urllib.request.OpenerDirector:
    """Build an opener pinning TCP connections to `pinned_ip` while preserving Host & TLS SNI."""
    if not pinned_ip:
        return urllib.request.build_opener(_NoRedirectHandler)

    normalized_host = hostname.strip().strip("[]").lower().rstrip(".")
    target_ip = pinned_ip

    class _PinnedHTTPConnection(http.client.HTTPConnection):
        def connect(self) -> None:
            matches_target = (
                not self._tunnel_host
                and self.host.strip("[]").lower().rstrip(".") == normalized_host
            )
            connect_host = target_ip if matches_target else self.host
            sys.audit("http.client.connect", self, connect_host, self.port)
            if matches_target and self._create_connection is socket.create_connection:
                self.sock = _connect_pinned_ip(
                    target_ip, self.port, self.timeout, self.source_address
                )
            else:
                self.sock = self._create_connection(
                    (connect_host, self.port), self.timeout, self.source_address
                )
            try:
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError as exc:
                if exc.errno != errno.ENOPROTOOPT:
                    raise
            if self._tunnel_host:
                self._tunnel()

    class _PinnedHTTPSConnection(_PinnedHTTPConnection, http.client.HTTPSConnection):
        def connect(self) -> None:
            _PinnedHTTPConnection.connect(self)
            if self._tunnel_host:
                server_hostname = self._tunnel_host
            elif self.host.strip("[]").lower().rstrip(".") == normalized_host:
                server_hostname = normalized_host or self.host
            else:
                server_hostname = self.host
            self.sock = self._context.wrap_socket(self.sock, server_hostname=server_hostname)

    class _PinnedHTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            return self.do_open(_PinnedHTTPConnection, req)

    class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            return self.do_open(_PinnedHTTPSConnection, req, context=self._context)

    return urllib.request.build_opener(
        _NoRedirectHandler, _PinnedHTTPHandler(), _PinnedHTTPSHandler()
    )


@contextmanager
def open_safe_url(url: str, *, timeout: int = REQUEST_TIMEOUT_SECONDS) -> Iterator[tuple[str, Any]]:
    """Open a public HTTP(S) resource with per-hop SSRF checks and IP pinning.

    Yields the final URL and the open response; the caller bounds what it reads.
    """
    current, hostname, validated_ips, used_fake_ip = validate_public_url_target(url)
    for _ in range(MAX_REDIRECTS + 1):
        pinned_ip = None if used_fake_ip else (validated_ips[0] if validated_ips else None)
        opener = build_pinned_opener(hostname, pinned_ip)
        req = urllib.request.Request(
            current,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,text/markdown,text/plain;q=0.9,*/*;q=0.5",
            },
        )
        try:
            resp = opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in {301, 302, 303, 307, 308}:
                location = exc.headers.get("Location")
                if not location:
                    raise WebSnapshotError("目标页面重定向缺少 Location 头") from exc
                current, hostname, validated_ips, used_fake_ip = validate_public_url_target(
                    urljoin(current, location)
                )
                continue
            if exc.code == 403:
                raise WebSnapshotError(
                    "目标站点拒绝直接抓取（HTTP 403，可能启用了登录或防爬验证）；请改用「本地 HTML / MD 文件」或「剪藏粘贴」导入"
                ) from exc
            raise WebSnapshotError(f"网页抓取失败（HTTP {exc.code}）") from exc
        except urllib.error.URLError as exc:
            raise WebSnapshotError(f"无法连接目标网页：{exc.reason}") from exc
        except (OSError, http.client.HTTPException) as exc:
            # urllib leaves timeouts and dropped connections during the response unwrapped.
            raise WebSnapshotError(f"无法连接目标网页：{exc or type(exc).__name__}") from exc
        with resp:
            yield current, resp
        return
    raise WebSnapshotError("网页重定向次数过多，已中止抓取")


def fetch_safe_url(
    url: str,
    *,
    max_bytes: int = MAX_HTML_BYTES,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> tuple[str, str, bytes]:
    """Fetch a public HTTP(S) resource with per-hop SSRF checks, IP pinning, and byte limits."""
    with open_safe_url(url, timeout=timeout) as (current, resp):
        content_type = resp.headers.get("Content-Type", "text/html")
        declared = resp.headers.get("Content-Length")
        if declared is not None:
            try:
                if int(declared) > max_bytes:
                    raise WebSnapshotError("网页内容体积超过限制")
            except ValueError:
                pass
        chunks: list[bytes] = []
        total = 0
        while True:
            try:
                chunk = resp.read(65536)
            except (OSError, http.client.HTTPException) as exc:
                raise WebSnapshotError(f"无法连接目标网页：{exc or type(exc).__name__}") from exc
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise WebSnapshotError("网页内容体积超过限制")
            chunks.append(chunk)
        encoding = (resp.headers.get("Content-Encoding") or "").strip().lower()
        data = decompress_bounded(
            b"".join(chunks),
            encoding,
            max_bytes,
            error_cls=WebSnapshotError,
            label="网页",
        )
        return current, content_type, data


def normalize_whitespace(text: str) -> str:
    return re.sub(r"[ \t\r\f\v]+", " ", text).strip()


def normalize_multiline(text: str) -> str:
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


class ArticleHTMLParser(HTMLParser):
    """Zero-trust HTML-to-WebBlock parser using Python stdlib only."""

    # Only non-void container tags may increment _skip_depth; HTML5 void elements
    # like <input> and <embed> have no closing tag and must NEVER be placed here.
    SKIP_TAGS = {
        "script",
        "style",
        "noscript",
        "iframe",
        "object",
        "svg",
        "canvas",
        "nav",
        "footer",
        "form",
        "button",
        "select",
        "textarea",
        "template",
    }
    VOID_TAGS = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
    # LaTeXML / arXiv metadata & footnote overlays that pollute headings/body.
    SKIP_CLASSES = {
        "ltx_pubnotes",
        "ltx_note_content",
        "ltx_role_thanks",
        "ltx_ERROR",
    }

    def __init__(self, base_url: str = "") -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self._saw_base_href = False
        self.doc_title = ""
        self._in_title = False
        self._skip_depth = 0
        self._skip_subtree_tag: str | None = None
        self._skip_subtree_depth = 0
        self._math_alttext_depth = 0
        self._math_script = False
        self._math_buf: list[str] = []
        self._is_latexml = False

        self._article_depth = 0
        self._saw_article = False
        self._article_blocks: list[dict[str, Any]] = []
        self._all_blocks: list[dict[str, Any]] = []

        self._active_tag: str | None = None
        self._active_single_line = False
        self._active_level: int = 0
        self._active_lang: str = ""
        self._active_text: list[str] = []
        self._in_pre = False

        self._list_stack: list[tuple[bool, list[str]]] = []
        self._li_buf: list[str] | None = None

        self._in_eqn_table = False
        self._eqn_table_depth = 0
        self._eqn_rows: list[tuple[list[str], str]] = []
        self._eqn_cur_math: list[str] = []
        self._eqn_cur_eqno: list[str] = []
        self._in_eqn_eqno = False

        self._in_table = False
        self._table_depth = 0
        self._table_is_latexml = False
        self._in_tr = False
        self._cell_is_header = False
        self._cell_buf: list[str] | None = None
        self._row_cells: list[tuple[bool, str]] = []
        self._table_headers: list[str] = []
        self._table_rows: list[list[str]] = []
        self._in_table_caption = False
        self._table_caption_buf: list[str] = []
        self._table_caption = ""

        self._in_figure = False
        self._in_algorithm = False
        self._figure_img: dict[str, str] | None = None
        self._figure_emitted_table: dict[str, Any] | None = None
        self._figure_caption = ""
        self._in_figcaption = False
        self._figcaption_buf: list[str] = []

    def _emit(self, block: dict[str, Any]) -> None:
        self._all_blocks.append(block)
        if self._article_depth > 0:
            self._article_blocks.append(block)

    def _flush_active(self) -> None:
        if self._active_tag is None:
            return
        tag = self._active_tag
        raw = "".join(self._active_text)
        if self._active_single_line:
            raw = " ".join(raw.split())
            self._active_single_line = False
        self._active_tag = None
        self._active_text = []

        if tag == "heading":
            text = _normalize_whitespace(raw)
            if text:
                if not self.doc_title and self._active_level == 1:
                    self.doc_title = text
                self._emit({"kind": "heading", "level": self._active_level, "text": text})
        elif tag == "paragraph":
            text = _normalize_whitespace(raw)
            if text:
                if (text.startswith("$$") and text.endswith("$$") and len(text) > 4) or (
                    text.startswith("\\[") and text.endswith("\\]") and len(text) > 4
                ):
                    tex = text[2:-2].strip()
                    if tex:
                        self._emit({"kind": "math_block", "tex": tex})
                        return
                self._emit({"kind": "paragraph", "text": text})
        elif tag == "blockquote":
            text = _normalize_multiline(raw)
            if text:
                self._emit({"kind": "blockquote", "text": text})
        elif tag == "code_block":
            code = _normalize_multiline(raw)
            if code:
                self._emit(
                    {
                        "kind": "code_block",
                        "language": self._active_lang,
                        "code": code,
                        "lines": code.split("\n"),
                    }
                )
        elif tag == "math_block":
            tex = _normalize_multiline(raw)
            if tex:
                self._emit({"kind": "math_block", "tex": tex})

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if tag == "base":
            if not self._saw_base_href:
                href = attr_map.get("href", "").strip()
                if href:
                    resolved = urljoin(self.base_url, href) if self.base_url else href
                    if resolved.lower().startswith(("http://", "https://")):
                        self.base_url = resolved
                        self._saw_base_href = True
            return

        if tag == "title":
            self._in_title = True
            return

        if tag == "script":
            script_type = attr_map.get("type", "").lower()
            if "math/tex" in script_type and "display" in script_type:
                self._flush_active()
                self._math_script = True
                self._math_buf = []
                return
            self._skip_depth += 1
            return

        if self._skip_subtree_depth > 0:
            if tag == self._skip_subtree_tag:
                self._skip_subtree_depth += 1
            return

        if tag in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "math" and self._math_alttext_depth > 0:
            self._math_alttext_depth += 1
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        classes = set(attr_map.get("class", "").split())
        if "ltx_document" in classes or "ltx_tabular" in classes or "ltx_equation" in classes:
            self._is_latexml = True
        if classes & self.SKIP_CLASSES and tag not in self.VOID_TAGS:
            self._skip_subtree_tag = tag
            self._skip_subtree_depth = 1
            return

        if self._in_eqn_table:
            if tag == "table":
                self._eqn_table_depth += 1
            elif tag == "tr":
                self._eqn_cur_math = []
                self._eqn_cur_eqno = []
            elif tag in {"td", "th"} and "ltx_eqn_eqno" in classes:
                self._in_eqn_eqno = True
            elif tag == "math":
                alttext = _normalize_whitespace(attr_map.get("alttext", ""))
                if alttext:
                    self._math_alttext_depth += 1
                    self._skip_depth += 1
                    self._eqn_cur_math.append(alttext)
            return

        if tag in {"article", "main"}:
            self._article_depth += 1
            self._saw_article = True
            return

        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._flush_active()
            self._active_tag = "heading"
            self._active_level = int(tag[1])
            self._active_text = []
            return

        if "ltx_listingline" in classes:
            # One line of a LaTeXML algorithm or listing. It has no <p>, and inside a float its
            # text would be dropped while its inline math became stand-alone equations.
            self._flush_active()
            self._active_tag = "paragraph"
            self._active_text = []
            self._active_single_line = True
            return

        if tag == "pre":
            self._flush_active()
            self._in_pre = True
            self._active_tag = "code_block"
            self._active_lang = ""
            self._active_text = []
            return

        if tag == "code" and self._in_pre:
            classes = attr_map.get("class", "")
            match = re.search(r"(?:language-|lang-)([A-Za-z0-9_+-]+)", classes)
            if match:
                self._active_lang = match.group(1).lower()
            return

        if tag == "math":
            alttext = _normalize_whitespace(attr_map.get("alttext", ""))
            display_mode = attr_map.get("display", "").strip().lower()
            if alttext:
                self._math_alttext_depth += 1
                self._skip_depth += 1
                if self._in_figcaption:
                    self._figcaption_buf.append(f"${alttext}$")
                elif self._in_table_caption:
                    self._table_caption_buf.append(f"${alttext}$")
                elif self._cell_buf is not None:
                    self._cell_buf.append(f"${alttext}$")
                elif self._li_buf is not None:
                    self._li_buf.append(f"${alttext}$")
                elif (
                    self._active_tag in {"paragraph", "heading", "blockquote"}
                    and display_mode != "block"
                ):
                    self._active_text.append(f"${alttext}$")
                else:
                    self._flush_active()
                    self._emit({"kind": "math_block", "tex": alttext})
                return
            self._flush_active()
            self._active_tag = "math_block"
            self._active_text = []
            return

        if tag == "blockquote":
            self._flush_active()
            self._active_tag = "blockquote"
            self._active_text = []
            return

        if (
            tag == "p"
            and not self._in_table
            and self._li_buf is None
            and self._active_tag != "blockquote"
        ):
            self._flush_active()
            self._active_tag = "paragraph"
            self._active_text = []
            return

        if tag == "br":
            if self._active_tag is not None:
                self._active_text.append("\n")
            elif self._li_buf is not None:
                self._li_buf.append(" ")
            return

        if tag in {"ul", "ol"} and not self._in_table:
            self._flush_active()
            self._list_stack.append((tag == "ol", []))
            return

        if tag == "li" and self._list_stack:
            self._li_buf = []
            return

        if tag == "table":
            if self._in_table:
                self._table_depth += 1
                return
            if classes & {"ltx_equation", "ltx_equationgroup", "ltx_eqn_table"}:
                self._flush_active()
                self._in_eqn_table = True
                self._eqn_table_depth = 1
                self._eqn_rows = []
                self._eqn_cur_math = []
                self._eqn_cur_eqno = []
                self._in_eqn_eqno = False
                return
            self._flush_active()
            self._in_table = True
            self._table_depth = 1
            self._table_is_latexml = self._is_latexml or bool(
                classes & {"ltx_tabular", "ltx_figure_panel"}
            )
            self._table_headers = []
            self._table_rows = []
            self._in_table_caption = False
            self._table_caption_buf = []
            self._table_caption = ""
            return

        if tag == "caption" and self._in_table and self._table_depth == 1:
            self._in_table_caption = True
            self._table_caption_buf = []
            return

        if tag == "tr" and self._in_table and self._table_depth == 1:
            self._in_tr = True
            self._row_cells = []
            return

        if tag in {"th", "td"} and self._in_tr and self._table_depth == 1:
            self._cell_is_header = tag == "th" or (
                self._table_is_latexml
                and not self._table_headers
                and not self._table_rows
                and bool(classes & {"ltx_th", "ltx_border_tt"})
            )
            self._cell_buf = []
            return

        if tag == "figure":
            self._flush_active()
            self._in_figure = True
            self._in_algorithm = "ltx_float_algorithm" in classes
            self._figure_img = None
            self._figure_emitted_table = None
            self._figure_caption = ""
            self._figcaption_buf = []
            return

        if tag == "figcaption" and self._in_figure:
            self._in_figcaption = True
            self._figcaption_buf = []
            return

        if tag == "img":
            raw_src = attr_map.get("src", "").strip()
            if not raw_src or raw_src.startswith("data:"):
                return
            resolved_src = urljoin(self.base_url, raw_src) if self.base_url else raw_src
            if not resolved_src.lower().startswith(("http://", "https://")):
                return
            alt = _normalize_whitespace(attr_map.get("alt", ""))
            if self._in_figure:
                if self._figure_img is None:
                    self._figure_img = {"src": resolved_src, "alt": alt}
            else:
                self._flush_active()
                self._emit({"kind": "figure", "src": resolved_src, "alt": alt, "caption": alt})

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
            return
        if tag == "script" and self._math_script:
            self._math_script = False
            tex = _normalize_multiline("".join(self._math_buf))
            self._math_buf = []
            if tex:
                self._emit({"kind": "math_block", "tex": tex})
            return
        if self._skip_subtree_depth > 0:
            if tag == self._skip_subtree_tag:
                self._skip_subtree_depth -= 1
                if self._skip_subtree_depth == 0:
                    self._skip_subtree_tag = None
            return
        if tag == "math" and self._math_alttext_depth > 0:
            self._math_alttext_depth -= 1
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag in self.SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return

        if self._in_eqn_table:
            if tag in {"td", "th"}:
                self._in_eqn_eqno = False
            elif tag == "tr":
                if self._eqn_cur_math:
                    eqno = _normalize_whitespace("".join(self._eqn_cur_eqno))
                    self._eqn_rows.append((list(self._eqn_cur_math), eqno))
                self._eqn_cur_math = []
                self._eqn_cur_eqno = []
            elif tag == "table":
                self._eqn_table_depth -= 1
                if self._eqn_table_depth <= 0:
                    self._in_eqn_table = False
                    self._eqn_table_depth = 0
                    for maths, eqno in self._eqn_rows:
                        tex = " ".join(maths).strip()
                        if not tex:
                            continue
                        if eqno and r"\tag" not in tex:
                            label = eqno.strip()
                            if label.startswith("(") and label.endswith(")"):
                                label = label[1:-1].strip()
                            if re.fullmatch(r"[A-Za-z0-9.+-]{1,16}", label):
                                tex = f"{tex} \\tag{{{label}}}"
                        self._emit({"kind": "math_block", "tex": tex})
                    self._eqn_rows = []
            return

        if tag in {"article", "main"}:
            self._flush_active()
            self._article_depth = max(0, self._article_depth - 1)
            return

        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and self._active_tag == "heading":
            self._flush_active()
            return
        if tag == "pre":
            self._in_pre = False
            if self._active_tag == "code_block":
                self._flush_active()
            return
        if tag == "math" and self._active_tag == "math_block":
            self._flush_active()
            return
        if tag == "blockquote" and self._active_tag == "blockquote":
            self._flush_active()
            return
        if tag == "p" and self._active_tag == "paragraph":
            self._flush_active()
            return

        if tag == "li" and self._li_buf is not None:
            text = _normalize_whitespace("".join(self._li_buf))
            self._li_buf = None
            if text and self._list_stack:
                self._list_stack[-1][1].append(text)
            return
        if tag in {"ul", "ol"} and self._list_stack:
            ordered, items = self._list_stack.pop()
            if items:
                self._emit({"kind": "list", "ordered": ordered, "items": items})
            return

        if tag in {"th", "td"} and self._cell_buf is not None and self._table_depth == 1:
            text = _normalize_whitespace("".join(self._cell_buf))
            if self._table_is_latexml:
                # Strip LaTeXML unparsed optional macro bracket artifacts such as "[][]".
                text = re.sub(r"^(?:\[\]\s*)+", "", text).strip()
            self._cell_buf = None
            self._row_cells.append((self._cell_is_header, text))
            return
        if tag == "tr" and self._in_tr and self._table_depth == 1:
            self._in_tr = False
            if self._row_cells:
                if not self._table_headers and all(is_h for is_h, _ in self._row_cells):
                    self._table_headers = [txt for _, txt in self._row_cells]
                else:
                    self._table_rows.append([txt for _, txt in self._row_cells])
            self._row_cells = []
            return
        if tag == "table" and self._in_table:
            self._table_depth -= 1
            if self._table_depth > 0:
                return
            self._in_table = False
            self._table_is_latexml = False
            self._in_table_caption = False
            caption_txt = self._table_caption or _normalize_whitespace(
                "".join(self._table_caption_buf)
            )
            self._table_caption_buf = []
            self._table_caption = ""
            if self._table_headers or self._table_rows:
                table_block: dict[str, Any] = {
                    "kind": "table",
                    "headers": self._table_headers,
                    "rows": self._table_rows,
                }
                if caption_txt:
                    table_block["caption"] = caption_txt
                elif self._in_figure and self._figure_caption:
                    table_block["caption"] = self._figure_caption
                self._emit(table_block)
                if self._in_figure:
                    self._figure_emitted_table = table_block
            self._table_headers = []
            self._table_rows = []
            return

        if tag == "caption" and self._in_table_caption:
            self._in_table_caption = False
            self._table_caption = _normalize_whitespace("".join(self._table_caption_buf))
            return

        if tag == "figcaption" and self._in_figcaption:
            self._in_figcaption = False
            self._figure_caption = _normalize_whitespace("".join(self._figcaption_buf))
            if self._in_algorithm and self._figure_caption:
                # An algorithm float has no image to carry the caption; keep it as its title line.
                self._emit({"kind": "paragraph", "text": self._figure_caption})
                self._figure_caption = ""
                self._figcaption_buf = []
            return
        if tag == "figure" and self._in_figure:
            self._flush_active()
            self._in_figure = False
            self._in_algorithm = False
            caption = self._figure_caption or _normalize_whitespace("".join(self._figcaption_buf))
            self._figcaption_buf = []
            self._figure_caption = ""
            if self._figure_emitted_table is not None:
                if caption and not self._figure_emitted_table.get("caption"):
                    self._figure_emitted_table["caption"] = caption
                self._figure_emitted_table = None
            elif self._figure_img:
                self._emit(
                    {
                        "kind": "figure",
                        "src": self._figure_img["src"],
                        "alt": self._figure_img["alt"],
                        "caption": caption or self._figure_img["alt"],
                    }
                )
            self._figure_img = None

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.doc_title = _normalize_whitespace(self.doc_title + " " + data)
            return
        if self._math_script:
            self._math_buf.append(data)
            return
        if self._skip_depth > 0 or self._skip_subtree_depth > 0:
            return
        if self._in_eqn_table:
            if self._in_eqn_eqno:
                self._eqn_cur_eqno.append(data)
            return
        if self._in_figcaption:
            self._figcaption_buf.append(data)
            return
        if self._in_table_caption:
            self._table_caption_buf.append(data)
            return
        if self._cell_buf is not None:
            self._cell_buf.append(data)
            return
        if self._li_buf is not None:
            self._li_buf.append(data)
            return
        if self._active_tag is not None:
            self._active_text.append(data)
            return
        if self._article_depth > 0 and data.strip() and not self._in_table and not self._in_figure:
            self._active_tag = "paragraph"
            self._active_text = [data]

    def finalize(self) -> tuple[str, list[dict[str, Any]]]:
        self._flush_active()
        chosen = (
            self._article_blocks
            if (self._saw_article and self._article_blocks)
            else self._all_blocks
        )
        return self.doc_title, chosen


def _assign_block_ids(raw_blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    numbered: list[dict[str, Any]] = []
    for index, block in enumerate(raw_blocks, start=1):
        numbered.append({"block_id": f"b-{index:04d}", **block})
    return numbered


def canonical_snapshot_hash(blocks: list[dict[str, Any]]) -> str:
    payload = {"schema": SCHEMA_VERSION, "blocks": blocks}
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


_normalize_whitespace = normalize_whitespace
_normalize_multiline = normalize_multiline
_ArticleHTMLParser = ArticleHTMLParser


def build_web_snapshot(
    raw_blocks: list[dict[str, Any]],
    *,
    title: str,
    origin_url: str = "",
    source_format: str | None = None,
    empty_error: str = "未能提取到有效正文内容",
) -> dict[str, Any]:
    """Finalize raw blocks into a canonical, content-addressed web-snapshot@1 document."""
    if not raw_blocks:
        raise WebSnapshotError(empty_error)
    blocks = _assign_block_ids(raw_blocks)
    snapshot: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "title": title,
        "origin_url": origin_url,
        "source_sha256": canonical_snapshot_hash(blocks),
        "blocks": blocks,
    }
    if source_format:
        snapshot["source_format"] = source_format
    return snapshot


def parse_html_snapshot(
    html_text: str, *, origin_url: str = "", title_override: str = ""
) -> dict[str, Any]:
    """Parse raw HTML into a sanitized, content-addressed web-snapshot@1 document."""
    parser = ArticleHTMLParser(base_url=origin_url)
    parser.feed(html_text)
    parser.close()
    detected_title, raw_blocks = parser.finalize()
    title = title_override.strip() or detected_title or origin_url or "未命名网页文章"
    return build_web_snapshot(
        raw_blocks,
        title=title,
        origin_url=origin_url,
        empty_error="未能从网页中提取到有效正文内容",
    )


def parse_markdown_snapshot(
    markdown_text: str, *, origin_url: str = "", title_override: str = ""
) -> dict[str, Any]:
    """Parse local Markdown into the exact same web-snapshot@1 block AST."""
    lines = markdown_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    raw_blocks: list[dict[str, Any]] = []
    detected_title = ""
    i = 0
    total = len(lines)

    while i < total:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        # Fenced code block
        fence_match = re.match(r"^```([A-Za-z0-9_+-]*)\s*$", stripped)
        if fence_match:
            lang = fence_match.group(1).lower()
            i += 1
            code_lines: list[str] = []
            while i < total and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < total:
                i += 1
            code = "\n".join(code_lines).rstrip("\n")
            if code:
                raw_blocks.append(
                    {
                        "kind": "code_block",
                        "language": lang,
                        "code": code,
                        "lines": code.split("\n"),
                    }
                )
            continue

        # Display math block $$ ... $$
        if stripped.startswith("$$"):
            if stripped.endswith("$$") and len(stripped) > 4:
                tex = stripped[2:-2].strip()
                if tex:
                    raw_blocks.append({"kind": "math_block", "tex": tex})
                i += 1
                continue
            i += 1
            math_lines: list[str] = []
            while i < total and not lines[i].strip().endswith("$$"):
                math_lines.append(lines[i])
                i += 1
            if i < total:
                tail = lines[i].strip()[:-2].strip()
                if tail:
                    math_lines.append(tail)
                i += 1
            tex = _normalize_multiline("\n".join(math_lines))
            if tex:
                raw_blocks.append({"kind": "math_block", "tex": tex})
            continue

        # ATX Heading
        heading_match = re.match(r"^(#{1,6})\s+(.+?)\s*#*$", stripped)
        if heading_match:
            level = len(heading_match.group(1))
            text = _normalize_whitespace(heading_match.group(2))
            if text:
                if not detected_title and level == 1:
                    detected_title = text
                raw_blocks.append({"kind": "heading", "level": level, "text": text})
            i += 1
            continue

        # Standalone Markdown image ![alt](url)
        img_match = re.fullmatch(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"([^\"]*)\")?\)", stripped)
        if img_match:
            alt = _normalize_whitespace(img_match.group(1))
            src = urljoin(origin_url, img_match.group(2)) if origin_url else img_match.group(2)
            caption = _normalize_whitespace(img_match.group(3) or "") or alt
            if src.lower().startswith(("http://", "https://")):
                raw_blocks.append({"kind": "figure", "src": src, "alt": alt, "caption": caption})
            i += 1
            continue

        # Blockquote
        if stripped.startswith(">"):
            quote_lines: list[str] = []
            while i < total and lines[i].strip().startswith(">"):
                quote_lines.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            text = _normalize_multiline("\n".join(quote_lines))
            if text:
                raw_blocks.append({"kind": "blockquote", "text": text})
            continue

        # Markdown pipe table
        if (
            "|" in stripped
            and i + 1 < total
            and re.fullmatch(r"\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?", lines[i + 1].strip())
        ):

            def split_row(raw_row: str) -> list[str]:
                inner = raw_row.strip().strip("|")
                return [_normalize_whitespace(cell) for cell in inner.split("|")]

            headers = split_row(stripped)
            i += 2
            rows: list[list[str]] = []
            while i < total and "|" in lines[i] and lines[i].strip():
                rows.append(split_row(lines[i]))
                i += 1
            raw_blocks.append({"kind": "table", "headers": headers, "rows": rows})
            continue

        # Ordered or unordered list
        ul_match = re.match(r"^[-*+]\s+(.+)$", stripped)
        ol_match = re.match(r"^\d+\.\s+(.+)$", stripped)
        if ul_match or ol_match:
            ordered = bool(ol_match)
            items: list[str] = []
            pattern = r"^\d+\.\s+(.+)$" if ordered else r"^[-*+]\s+(.+)$"
            while i < total:
                m = re.match(pattern, lines[i].strip())
                if not m:
                    break
                items.append(_normalize_whitespace(m.group(1)))
                i += 1
            if items:
                raw_blocks.append({"kind": "list", "ordered": ordered, "items": items})
            continue

        # Paragraph
        para_lines: list[str] = []
        while i < total:
            cur = lines[i].strip()
            if (
                not cur
                or cur.startswith("```")
                or cur.startswith("$$")
                or cur.startswith(">")
                or re.match(r"^#{1,6}\s+", cur)
                or re.match(r"^[-*+]\s+", cur)
                or re.match(r"^\d+\.\s+", cur)
            ):
                break
            para_lines.append(cur)
            i += 1
        text = _normalize_whitespace(" ".join(para_lines))
        if text:
            raw_blocks.append({"kind": "paragraph", "text": text})

    title = title_override.strip() or detected_title or origin_url or "未命名技术文章"
    return build_web_snapshot(
        raw_blocks,
        title=title,
        origin_url=origin_url,
        empty_error="未能从 Markdown 中提取到有效正文内容",
    )


def archive_snapshot_images(
    snapshot: dict[str, Any],
    assets_dir: Path,
    *,
    on_progress: Callable[[int, int], None] | None = None,
    deadline: float | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Best-effort concurrent local content-addressed archival of public figure images."""
    blocks = [dict(block) for block in snapshot["blocks"]]
    targets: list[tuple[int, str]] = []
    for index, block in enumerate(blocks):
        if block.get("kind") != "figure":
            continue
        src = str(block.get("src") or "").strip()
        if src.startswith(("http://", "https://")):
            targets.append((index, src))
        if len(targets) >= MAX_IMAGES_PER_SNAPSHOT:
            break
    if not targets:
        return snapshot

    def _stopped() -> bool:
        if cancel_check is not None and cancel_check():
            return True
        if deadline is not None and time.monotonic() >= deadline:
            return True
        return False

    def _download(item: tuple[int, str]) -> tuple[int, str, bytes] | None:
        if _stopped():
            return None
        idx, src = item
        req_timeout = 10
        if deadline is not None:
            rem = deadline - time.monotonic()
            if rem <= 0.5:
                return None
            req_timeout = max(1, min(10, int(rem)))
        try:
            _, content_type, data = fetch_safe_url(
                src, max_bytes=MAX_IMAGE_BYTES, timeout=req_timeout
            )
        except WebSnapshotError:
            return None
        mime = content_type.split(";", 1)[0].strip().lower()
        ext = ALLOWED_IMAGE_TYPES.get(mime)
        if ext is None:
            guessed = mimetypes.guess_extension(mime)
            if guessed in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                ext = ".jpg" if guessed == ".jpeg" else guessed
        if ext is None or not data:
            return None
        return idx, ext, data

    changed = False
    completed = 0
    total = len(targets)
    pool = ThreadPoolExecutor(max_workers=min(4, total), thread_name_prefix="xuntu-web-img")
    try:
        futures = [pool.submit(_download, item) for item in targets]
        wait_timeout = max(0.5, deadline - time.monotonic()) if deadline is not None else None
        try:
            for fut in as_completed(futures, timeout=wait_timeout):
                completed += 1
                if on_progress is not None:
                    on_progress(completed, total)
                if _stopped():
                    for pending in futures:
                        pending.cancel()
                    break
                result = fut.result()
                if result is None:
                    continue
                idx, ext, data = result
                asset_sha = hashlib.sha256(data).hexdigest()
                assets_dir.mkdir(parents=True, exist_ok=True)
                asset_name = f"{asset_sha}{ext}"
                target = assets_dir / asset_name
                if not target.exists():
                    target.write_bytes(data)
                blocks[idx]["asset_sha256"] = asset_sha
                blocks[idx]["asset_filename"] = asset_name
                changed = True
        except TimeoutError:
            for pending in futures:
                pending.cancel()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    if not changed:
        return snapshot
    digest = canonical_snapshot_hash(blocks)
    return {**snapshot, "blocks": blocks, "source_sha256": digest}


def block_searchable_text(block: dict[str, Any]) -> str:
    """Return the canonical plain text string for a WebBlock used in offset anchoring."""
    kind = block.get("kind")
    if kind in {"heading", "paragraph", "blockquote"}:
        return str(block.get("text") or "")
    if kind == "code_block":
        return str(block.get("code") or "")
    if kind == "math_block":
        return str(block.get("tex") or "")
    if kind == "list":
        return "\n".join(str(item) for item in block.get("items") or [])
    if kind == "table":
        rows = []
        if block.get("headers"):
            rows.append(" | ".join(str(cell) for cell in block["headers"]))
        for row in block.get("rows") or []:
            rows.append(" | ".join(str(cell) for cell in row))
        return "\n".join(rows)
    if kind == "figure":
        return str(block.get("caption") or block.get("alt") or "")
    return ""


def load_verified_web_snapshot(data_root: Path, paper: PaperRecord) -> dict[str, Any]:
    """Read and SHA-256 verify a stored web-snapshot@1 document (standalone or companion)."""
    ident = paper["id"]
    root = data_root.resolve()
    directory = (root / ident).resolve()
    if directory.parent != root or directory.name != ident:
        raise WebSnapshotError("网页快照目录不可访问")
    snap_path = (directory / "web_snapshot.json").resolve()
    if not snap_path.is_relative_to(directory) or not snap_path.is_file() or snap_path.is_symlink():
        raise WebSnapshotError("网页快照文件不存在或不可访问")
    try:
        snapshot = json.loads(snap_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise WebSnapshotError("网页快照文件损坏") from error
    if not isinstance(snapshot, dict) or snapshot.get("schema") != SCHEMA_VERSION:
        raise WebSnapshotError("不支持的网页快照格式")
    blocks = snapshot.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        raise WebSnapshotError("网页快照缺少正文块")
    actual = canonical_snapshot_hash(blocks)
    if paper.get("media_kind") == "web":
        expected_sha = paper.get("sha256")
    else:
        companion = paper.get("companion_html")
        expected_sha = companion.get("sha256") if isinstance(companion, dict) else None
    if not expected_sha or actual != expected_sha or snapshot.get("source_sha256") != actual:
        raise WebSnapshotError("网页快照校验和与记录不一致，原内容未被覆盖")
    return snapshot


def verify_web_anchor_in_snapshot(
    snapshot: dict[str, Any], web_anchor: dict[str, Any], quote: str
) -> None:
    """Verify a web_block anchor's block_id, Unicode offsets, and quote match the immutable snapshot."""
    block_id = web_anchor.get("blockId")
    start = web_anchor.get("start")
    end = web_anchor.get("end")
    block = next((b for b in snapshot["blocks"] if b.get("block_id") == block_id), None)
    if block is None:
        raise WebSnapshotError(f"网页快照中不存在段落块 {block_id}")
    text = block_searchable_text(block)
    if (
        type(start) is not int
        or type(end) is not int
        or start < 0
        or end < start
        or end > len(text)
    ):
        raise WebSnapshotError("网页锚点字符偏移越界")
    if quote and text[start:end] != quote:
        raise WebSnapshotError("网页锚点引文与不可变快照原文不一致")
