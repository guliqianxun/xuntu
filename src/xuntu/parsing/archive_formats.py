"""Zero-dependency, zero-trust EPUB and DOCX parsers emitting canonical web-snapshot@1.

Security boundaries:
- Strict ZIP bomb protection: limits entry count, total declared uncompressed size,
  and actual streamed bytes read per member.
- Path traversal protection: normalizes internal archive paths with posixpath and
  rejects escaping paths (`..` or leading `/`).
- Magic-byte image validation: embedded figures are verified by header bytes
  (PNG/JPEG/GIF/WebP) and content-addressed by SHA-256 before archival.
- Python's xml.etree.ElementTree does not resolve external entities by default.
"""

from __future__ import annotations

import hashlib
import io
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from xuntu.parsing.web_snapshot import (
    MAX_IMAGE_BYTES,
    ArticleHTMLParser,
    WebSnapshotError,
    build_web_snapshot,
    normalize_multiline,
    normalize_whitespace,
)

MAX_ARCHIVE_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MiB
MAX_ARCHIVE_ENTRIES = 1200
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 150 * 1024 * 1024  # 150 MiB total
MAX_TEXT_ENTRY_BYTES = 16 * 1024 * 1024  # 16 MiB per XML/XHTML file
MAX_EMBEDDED_IMAGES = 32
_EPUB_SYNTHETIC_ORIGIN = "https://epub.local/"


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _attr_local(elem: ET.Element, name: str) -> str:
    for key, val in elem.attrib.items():
        if _local_name(key) == name:
            return val
    return ""


def _safe_zip_path(raw: str) -> str | None:
    cleaned = unquote(raw or "").replace("\\", "/").split("#", 1)[0].split("?", 1)[0].strip()
    if not cleaned:
        return None
    normalized = posixpath.normpath(cleaned.lstrip("/"))
    if normalized in {"", "."} or normalized.startswith("../") or normalized == "..":
        return None
    return normalized


def _resolve_relative_zip_path(base_file: str, href: str) -> str | None:
    cleaned = unquote(href or "").replace("\\", "/").split("#", 1)[0].split("?", 1)[0].strip()
    if not cleaned or cleaned.startswith(("http://", "https://", "data:", "mailto:")):
        return None
    if cleaned.startswith("/"):
        joined = cleaned.lstrip("/")
    else:
        base_dir = posixpath.dirname(base_file)
        joined = posixpath.join(base_dir, cleaned) if base_dir else cleaned
    normalized = posixpath.normpath(joined)
    if normalized in {"", "."} or normalized.startswith("../") or normalized == "..":
        return None
    return normalized


def detect_image_extension(data: bytes) -> str | None:
    """Identify safe raster image formats strictly from magic bytes."""
    if len(data) < 12:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _open_safe_zip(
    raw_bytes: bytes, *, format_label: str
) -> tuple[zipfile.ZipFile, dict[str, zipfile.ZipInfo]]:
    if not raw_bytes:
        raise WebSnapshotError(f"{format_label} 文件为空")
    if len(raw_bytes) > MAX_ARCHIVE_UPLOAD_BYTES:
        raise WebSnapshotError(f"{format_label} 文件体积超过 50 MB 上限")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as error:
        raise WebSnapshotError(f"无效的 {format_label} 文件（ZIP 容器损坏）") from error

    infos = zf.infolist()
    if len(infos) > MAX_ARCHIVE_ENTRIES:
        zf.close()
        raise WebSnapshotError(f"{format_label} 压缩包条目数过多（超过 {MAX_ARCHIVE_ENTRIES} 项）")

    total_uncompressed = 0
    index: dict[str, zipfile.ZipInfo] = {}
    for info in infos:
        total_uncompressed += max(0, info.file_size)
        if total_uncompressed > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
            zf.close()
            raise WebSnapshotError(f"{format_label} 解压体积超过安全上限，已拦截")
        safe_name = _safe_zip_path(info.filename)
        if safe_name and not info.is_dir():
            index[safe_name] = info
            index.setdefault(safe_name.lower(), info)
    return zf, index


def _read_zip_member(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    path: str,
    *,
    max_bytes: int,
) -> bytes | None:
    safe_path = _safe_zip_path(path)
    if not safe_path:
        return None
    info = index.get(safe_path) or index.get(safe_path.lower())
    if info is None:
        return None
    if info.file_size > max_bytes:
        raise WebSnapshotError(f"文档内部文件 {safe_path} 体积超过安全上限")
    with zf.open(info, "r") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise WebSnapshotError(f"文档内部文件 {safe_path} 解压后超过安全上限")
    return data


def _register_embedded_image(
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    zip_path: str,
    assets_out: dict[str, bytes] | None,
    archived_count: list[int],
) -> tuple[str, str] | None:
    """Extract, validate, and content-address an embedded image from a ZIP document."""
    if archived_count[0] >= MAX_EMBEDDED_IMAGES:
        return None
    try:
        data = _read_zip_member(zf, index, zip_path, max_bytes=MAX_IMAGE_BYTES)
    except WebSnapshotError:
        return None
    if not data:
        return None
    ext = detect_image_extension(data)
    if ext is None:
        return None
    sha = hashlib.sha256(data).hexdigest()
    filename = f"{sha}{ext}"
    if assets_out is not None and filename not in assets_out:
        assets_out[filename] = data
    archived_count[0] += 1
    return sha, filename


# ---------------------------------------------------------------------------
# EPUB Parser
# ---------------------------------------------------------------------------


def _is_epub_html(path: str, media_type: str) -> bool:
    return "html" in media_type or path.lower().endswith((".xhtml", ".html", ".htm"))


def _find_epub_opf_path(zf: zipfile.ZipFile, index: dict[str, zipfile.ZipInfo]) -> str | None:
    container_bytes = _read_zip_member(zf, index, "META-INF/container.xml", max_bytes=1024 * 1024)
    if container_bytes:
        try:
            root = ET.fromstring(container_bytes)
            for elem in root.iter():
                if _local_name(elem.tag) == "rootfile":
                    full_path = _safe_zip_path(_attr_local(elem, "full-path"))
                    if full_path and (full_path in index or full_path.lower() in index):
                        return full_path
        except ET.ParseError:
            pass
    for key, info in index.items():
        if key == _safe_zip_path(info.filename) and key.lower().endswith(".opf"):
            return key
    return None


def parse_epub_snapshot(
    raw_bytes: bytes,
    *,
    origin_url: str = "",
    title_override: str = "",
    filename: str = "",
    assets_out: dict[str, bytes] | None = None,
) -> dict[str, Any]:
    """Parse an EPUB archive into a canonical web-snapshot@1 document."""
    zf, index = _open_safe_zip(raw_bytes, format_label="EPUB")
    try:
        opf_path = _find_epub_opf_path(zf, index)
        detected_title = ""
        spine_paths: list[str] = []

        if opf_path:
            opf_bytes = _read_zip_member(zf, index, opf_path, max_bytes=MAX_TEXT_ENTRY_BYTES)
            if opf_bytes:
                try:
                    opf_root = ET.fromstring(opf_bytes)
                except ET.ParseError as error:
                    raise WebSnapshotError("EPUB 目录元数据（OPF）解析失败") from error

                manifest: dict[str, tuple[str, str]] = {}
                for elem in opf_root.iter():
                    lname = _local_name(elem.tag)
                    if lname == "title" and not detected_title:
                        txt = normalize_whitespace("".join(elem.itertext()))
                        if txt:
                            detected_title = txt
                    elif lname == "item":
                        item_id = _attr_local(elem, "id")
                        href = _attr_local(elem, "href")
                        mtype = _attr_local(elem, "media-type").lower()
                        resolved = _resolve_relative_zip_path(opf_path, href)
                        if item_id and resolved:
                            manifest[item_id] = (resolved, mtype)

                linear_paths: list[str] = []
                all_spine_paths: list[str] = []
                for elem in opf_root.iter():
                    if _local_name(elem.tag) == "itemref":
                        idref = _attr_local(elem, "idref")
                        linear = _attr_local(elem, "linear").lower()
                        entry = manifest.get(idref)
                        if not entry:
                            continue
                        path, mtype = entry
                        if _is_epub_html(path, mtype):
                            all_spine_paths.append(path)
                            if linear != "no":
                                linear_paths.append(path)
                spine_paths = linear_paths or all_spine_paths

                if not spine_paths:
                    for path, mtype in manifest.values():
                        if _is_epub_html(path, mtype):
                            spine_paths.append(path)

        if not spine_paths:
            seen_files: set[str] = set()
            for info in zf.infolist():
                safe = _safe_zip_path(info.filename)
                if (
                    safe
                    and safe not in seen_files
                    and safe.lower().endswith((".xhtml", ".html", ".htm"))
                ):
                    seen_files.add(safe)
                    spine_paths.append(safe)

        if not spine_paths:
            raise WebSnapshotError("未能从 EPUB 中找到可读章节（XHTML/HTML）")

        raw_blocks: list[dict[str, Any]] = []
        archived_count = [0]
        seen_chapters: set[str] = set()

        for chapter_path in spine_paths:
            if chapter_path in seen_chapters:
                continue
            seen_chapters.add(chapter_path)
            chapter_bytes = _read_zip_member(
                zf, index, chapter_path, max_bytes=MAX_TEXT_ENTRY_BYTES
            )
            if not chapter_bytes:
                continue
            chapter_html = chapter_bytes.decode("utf-8", errors="replace")
            parser = ArticleHTMLParser(base_url=f"{_EPUB_SYNTHETIC_ORIGIN}{chapter_path}")
            parser.feed(chapter_html)
            parser.close()
            chapter_title, chapter_blocks = parser.finalize()
            if not detected_title and chapter_title:
                detected_title = chapter_title

            for block in chapter_blocks:
                if block.get("kind") == "figure":
                    src = str(block.get("src") or "")
                    if src.startswith(_EPUB_SYNTHETIC_ORIGIN):
                        zip_img_path = unquote(src[len(_EPUB_SYNTHETIC_ORIGIN) :])
                        archived = _register_embedded_image(
                            zf, index, zip_img_path, assets_out, archived_count
                        )
                        if archived is None:
                            # Skip unreadable/non-raster images (e.g. SVG cover placeholders without caption)
                            if block.get("caption"):
                                raw_blocks.append(
                                    {
                                        "kind": "figure",
                                        "src": "",
                                        "alt": block.get("alt") or "",
                                        "caption": block["caption"],
                                    }
                                )
                            continue
                        asset_sha, asset_name = archived
                        raw_blocks.append(
                            {
                                "kind": "figure",
                                "src": "",
                                "alt": block.get("alt") or "",
                                "caption": block.get("caption") or block.get("alt") or "",
                                "asset_sha256": asset_sha,
                                "asset_filename": asset_name,
                            }
                        )
                        continue
                raw_blocks.append(block)
    finally:
        zf.close()

    title = (
        title_override.strip()
        or detected_title
        or (Path(filename).stem if filename else "")
        or "未命名 EPUB 电子书"
    )
    return build_web_snapshot(
        raw_blocks,
        title=title,
        origin_url=origin_url,
        source_format="epub",
        empty_error="未能从 EPUB 中提取到有效正文内容",
    )


# ---------------------------------------------------------------------------
# DOCX Parser (with Office Math OMML -> LaTeX & embedded figure extraction)
# ---------------------------------------------------------------------------

_OMML_ACCENT_MAP = {
    "\u0302": r"\hat",
    "^": r"\hat",
    "\u0303": r"\tilde",
    "~": r"\tilde",
    "\u0304": r"\bar",
    "\u0305": r"\bar",
    "\u0307": r"\dot",
    "\u0308": r"\ddot",
    "\u20d7": r"\vec",
    "\u2192": r"\vec",
}

_OMML_NARY_MAP = {
    "\u2211": r"\sum",
    "\u220f": r"\prod",
    "\u222b": r"\int",
    "\u222c": r"\iint",
    "\u222d": r"\iiint",
    "\u222e": r"\oint",
    "\u22c2": r"\bigcap",
    "\u22c3": r"\bigcup",
}

_ORDERED_NUM_FMTS = {
    "decimal",
    "decimalzero",
    "lowerroman",
    "upperroman",
    "lowerletter",
    "upperletter",
    "chinesecounting",
    "chinesecountingthousand",
    "ideographdigital",
    "ordinal",
}


def _find_child(elem: ET.Element, local_name: str) -> ET.Element | None:
    for child in elem:
        if _local_name(child.tag) == local_name:
            return child
    return None


def _omml_to_latex(node: ET.Element) -> str:
    """Convert an Office Math (OMML) XML subtree into clean KaTeX-compatible LaTeX."""
    lname = _local_name(node.tag)
    if lname in {"oMath", "oMathPara", "e", "num", "den", "sub", "sup", "deg", "fName", "lim"}:
        return "".join(_omml_to_latex(child) for child in node).strip()
    if lname == "r":
        parts = []
        for child in node:
            if _local_name(child.tag) == "t" and child.text:
                parts.append(child.text)
        return "".join(parts)
    if lname == "t":
        return node.text or ""
    if lname == "f":
        num = _find_child(node, "num")
        den = _find_child(node, "den")
        num_tex = _omml_to_latex(num) if num is not None else ""
        den_tex = _omml_to_latex(den) if den is not None else ""
        return rf"\frac{{{num_tex}}}{{{den_tex}}}"
    if lname == "sSup":
        base = _find_child(node, "e")
        sup = _find_child(node, "sup")
        return f"{_omml_to_latex(base) if base is not None else ''}^{{{_omml_to_latex(sup) if sup is not None else ''}}}"
    if lname == "sSub":
        base = _find_child(node, "e")
        sub = _find_child(node, "sub")
        return f"{_omml_to_latex(base) if base is not None else ''}_{{{_omml_to_latex(sub) if sub is not None else ''}}}"
    if lname == "sSubSup":
        base = _find_child(node, "e")
        sub = _find_child(node, "sub")
        sup = _find_child(node, "sup")
        b = _omml_to_latex(base) if base is not None else ""
        sb = _omml_to_latex(sub) if sub is not None else ""
        sp = _omml_to_latex(sup) if sup is not None else ""
        return f"{b}_{{{sb}}}^{{{sp}}}"
    if lname == "rad":
        deg = _find_child(node, "deg")
        base = _find_child(node, "e")
        deg_tex = _omml_to_latex(deg) if deg is not None else ""
        base_tex = _omml_to_latex(base) if base is not None else ""
        return rf"\sqrt[{deg_tex}]{{{base_tex}}}" if deg_tex else rf"\sqrt{{{base_tex}}}"
    if lname == "nary":
        pr = _find_child(node, "naryPr")
        op = r"\sum"
        if pr is not None:
            chr_el = _find_child(pr, "chr")
            if chr_el is not None:
                ch = _attr_local(chr_el, "val")
                op = _OMML_NARY_MAP.get(ch, ch or r"\sum")
        sub = _find_child(node, "sub")
        sup = _find_child(node, "sup")
        body = _find_child(node, "e")
        out = op
        if sub is not None:
            sub_tex = _omml_to_latex(sub)
            if sub_tex:
                out += f"_{{{sub_tex}}}"
        if sup is not None:
            sup_tex = _omml_to_latex(sup)
            if sup_tex:
                out += f"^{{{sup_tex}}}"
        if body is not None:
            body_tex = _omml_to_latex(body)
            if body_tex:
                out += f" {body_tex}"
        return out
    if lname == "d":
        pr = _find_child(node, "dPr")
        beg, end = "(", ")"
        if pr is not None:
            beg_el = _find_child(pr, "begChr")
            end_el = _find_child(pr, "endChr")
            if beg_el is not None:
                beg = _attr_local(beg_el, "val") or "("
            if end_el is not None:
                end = _attr_local(end_el, "val") or ")"
        inner = ", ".join(_omml_to_latex(c) for c in node if _local_name(c.tag) == "e")
        if beg in {"{", "}"}:
            beg = "\\" + beg
        if end in {"{", "}"}:
            end = "\\" + end
        return rf"\left{beg}{inner}\right{end}"
    if lname == "func":
        fname = _find_child(node, "fName")
        body = _find_child(node, "e")
        fn = _omml_to_latex(fname) if fname is not None else ""
        bd = _omml_to_latex(body) if body is not None else ""
        return f"{fn} {bd}".strip()
    if lname == "acc":
        pr = _find_child(node, "accPr")
        cmd = r"\hat"
        if pr is not None:
            chr_el = _find_child(pr, "chr")
            if chr_el is not None:
                cmd = _OMML_ACCENT_MAP.get(_attr_local(chr_el, "val"), r"\hat")
        body = _find_child(node, "e")
        return f"{cmd}{{{_omml_to_latex(body) if body is not None else ''}}}"
    if lname == "m":
        rows = []
        for mr in node:
            if _local_name(mr.tag) == "mr":
                cells = [_omml_to_latex(c) for c in mr if _local_name(c.tag) == "e"]
                rows.append(" & ".join(cells))
        return r"\begin{matrix}" + r" \\ ".join(rows) + r"\end{matrix}"
    if lname.endswith("Pr"):
        return ""
    return "".join(_omml_to_latex(child) for child in node)


def _read_docx_core_title(zf: zipfile.ZipFile, index: dict[str, zipfile.ZipInfo]) -> str:
    core_bytes = _read_zip_member(zf, index, "docProps/core.xml", max_bytes=1024 * 1024)
    if not core_bytes:
        return ""
    try:
        root = ET.fromstring(core_bytes)
    except ET.ParseError:
        return ""
    for elem in root.iter():
        if _local_name(elem.tag) == "title":
            txt = normalize_whitespace("".join(elem.itertext()))
            if txt:
                return txt
    return ""


def _read_docx_rels(zf: zipfile.ZipFile, index: dict[str, zipfile.ZipInfo]) -> dict[str, str]:
    rels_bytes = _read_zip_member(
        zf, index, "word/_rels/document.xml.rels", max_bytes=2 * 1024 * 1024
    )
    if not rels_bytes:
        return {}
    try:
        root = ET.fromstring(rels_bytes)
    except ET.ParseError:
        return {}
    rels: dict[str, str] = {}
    for elem in root.iter():
        if _local_name(elem.tag) == "Relationship":
            rid = _attr_local(elem, "Id")
            target = _attr_local(elem, "Target")
            target_mode = _attr_local(elem, "TargetMode").lower()
            if rid and target and target_mode != "external":
                resolved = _resolve_relative_zip_path("word/document.xml", target)
                if resolved:
                    rels[rid] = resolved
    return rels


def _read_docx_numbering(
    zf: zipfile.ZipFile, index: dict[str, zipfile.ZipInfo]
) -> dict[tuple[str, str], bool]:
    """Return {(numId, ilvl): is_ordered} mapping from word/numbering.xml."""
    num_bytes = _read_zip_member(zf, index, "word/numbering.xml", max_bytes=4 * 1024 * 1024)
    if not num_bytes:
        return {}
    try:
        root = ET.fromstring(num_bytes)
    except ET.ParseError:
        return {}

    abstract_fmts: dict[tuple[str, str], bool] = {}
    num_to_abstract: dict[str, str] = {}
    for elem in root:
        lname = _local_name(elem.tag)
        if lname == "abstractNum":
            abs_id = _attr_local(elem, "abstractNumId")
            for child in elem:
                if _local_name(child.tag) == "lvl":
                    ilvl = _attr_local(child, "ilvl") or "0"
                    fmt_el = _find_child(child, "numFmt")
                    fmt_val = _attr_local(fmt_el, "val").lower() if fmt_el is not None else ""
                    abstract_fmts[(abs_id, ilvl)] = fmt_val in _ORDERED_NUM_FMTS
        elif lname == "num":
            num_id = _attr_local(elem, "numId")
            abs_ref = _find_child(elem, "abstractNumId")
            if num_id and abs_ref is not None:
                num_to_abstract[num_id] = _attr_local(abs_ref, "val")

    result: dict[tuple[str, str], bool] = {}
    for num_id, abs_id in num_to_abstract.items():
        for (a_id, ilvl), is_ord in abstract_fmts.items():
            if a_id == abs_id:
                result[(num_id, ilvl)] = is_ord
    return result


def _parse_outline_level(ppr: ET.Element | None) -> int | None:
    if ppr is None:
        return None
    ol = _find_child(ppr, "outlineLvl")
    if ol is None:
        return None
    try:
        lvl_num = int(_attr_local(ol, "val"))
        if 0 <= lvl_num <= 5:
            return lvl_num + 1
    except ValueError:
        pass
    return None


def _read_docx_styles(
    zf: zipfile.ZipFile, index: dict[str, zipfile.ZipInfo]
) -> dict[str, tuple[str, int | None]]:
    """Return {styleId: (style_name_lower, outline_level_1based_or_None)}."""
    styles_bytes = _read_zip_member(zf, index, "word/styles.xml", max_bytes=4 * 1024 * 1024)
    if not styles_bytes:
        return {}
    try:
        root = ET.fromstring(styles_bytes)
    except ET.ParseError:
        return {}
    styles: dict[str, tuple[str, int | None]] = {}
    for elem in root:
        if _local_name(elem.tag) != "style":
            continue
        style_id = _attr_local(elem, "styleId")
        if not style_id:
            continue
        name_el = _find_child(elem, "name")
        style_name = (_attr_local(name_el, "val") if name_el is not None else style_id).lower()
        styles[style_id] = (style_name, _parse_outline_level(_find_child(elem, "pPr")))
    return styles


def _classify_docx_paragraph(
    p_elem: ET.Element,
    styles: dict[str, tuple[str, int | None]],
    numbering: dict[tuple[str, str], bool],
) -> tuple[str, int, bool, bool]:
    """Return (kind, heading_level, is_ordered_list, is_title_style)."""
    ppr = _find_child(p_elem, "pPr")
    if ppr is None:
        return ("paragraph", 0, False, False)

    style_id = ""
    style_name = ""
    outline_lvl: int | None = None

    pstyle = _find_child(ppr, "pStyle")
    if pstyle is not None:
        style_id = _attr_local(pstyle, "val")
        if style_id in styles:
            style_name, outline_lvl = styles[style_id]
        else:
            style_name = style_id.lower()

    direct_ol = _parse_outline_level(ppr)
    if direct_ol is not None:
        outline_lvl = direct_ol

    combined = f"{style_id.lower()} {style_name}"
    if style_name == "title" or style_id.lower() == "title":
        return ("heading", 1, False, True)
    if style_name == "subtitle" or style_id.lower() == "subtitle":
        return ("heading", 2, False, False)

    m_heading = re.search(r"(?:heading|标题|toc)\s*([1-6])", combined)
    if m_heading:
        return ("heading", int(m_heading.group(1)), False, False)
    if outline_lvl is not None:
        return ("heading", outline_lvl, False, False)

    if any(tok in combined for tok in ("quote", "blockquote", "引文", "引用")):
        return ("blockquote", 0, False, False)
    if any(tok in combined for tok in ("code", "verbatim", "preformatted", "sourcecode")):
        return ("code_block", 0, False, False)

    num_pr = _find_child(ppr, "numPr")
    if num_pr is not None:
        num_id_el = _find_child(num_pr, "numId")
        ilvl_el = _find_child(num_pr, "ilvl")
        num_id = _attr_local(num_id_el, "val") if num_id_el is not None else ""
        ilvl = _attr_local(ilvl_el, "val") if ilvl_el is not None else "0"
        if num_id and num_id != "0":
            is_ordered = numbering.get((num_id, ilvl), False)
            return ("list", 0, is_ordered, False)

    if "list" in combined or "列表" in combined:
        is_ordered = "number" in combined or "ordered" in combined
        return ("list", 0, is_ordered, False)

    return ("paragraph", 0, False, False)


def _extract_docx_paragraph_content(
    p_elem: ET.Element,
    *,
    zf: zipfile.ZipFile,
    index: dict[str, zipfile.ZipInfo],
    rels: dict[str, str],
    assets_out: dict[str, bytes] | None,
    archived_count: list[int],
) -> tuple[str, list[str], list[dict[str, Any]]]:
    """Extract (text_with_inline_math, display_math_list, figure_blocks) from a <w:p>."""
    text_parts: list[str] = []
    display_maths: list[str] = []
    figures: list[dict[str, Any]] = []

    def walk_inline(node: ET.Element) -> None:
        lname = _local_name(node.tag)
        if lname == "pPr" or lname == "rPr":
            return
        if lname == "oMathPara":
            tex = _omml_to_latex(node).strip()
            if tex:
                display_maths.append(tex)
            return
        if lname == "oMath":
            tex = _omml_to_latex(node).strip()
            if tex:
                text_parts.append(f"${tex}$")
            return
        if lname == "t":
            if node.text:
                text_parts.append(node.text)
            return
        if lname == "tab":
            text_parts.append("\t")
            return
        if lname in {"br", "cr"}:
            text_parts.append("\n")
            return
        if lname in {"drawing", "pict"}:
            alt = ""
            rids: list[str] = []
            for sub in node.iter():
                sl = _local_name(sub.tag)
                if sl == "docPr" and not alt:
                    alt = normalize_whitespace(
                        _attr_local(sub, "descr") or _attr_local(sub, "name")
                    )
                elif sl == "blip":
                    rid = _attr_local(sub, "embed")
                    if rid:
                        rids.append(rid)
                elif sl == "imagedata":
                    rid = _attr_local(sub, "id")
                    if rid:
                        rids.append(rid)
            for rid in rids:
                zip_path = rels.get(rid)
                if not zip_path:
                    continue
                archived = _register_embedded_image(zf, index, zip_path, assets_out, archived_count)
                if archived is not None:
                    asset_sha, asset_name = archived
                    figures.append(
                        {
                            "kind": "figure",
                            "src": "",
                            "alt": alt,
                            "caption": alt,
                            "asset_sha256": asset_sha,
                            "asset_filename": asset_name,
                        }
                    )
            return
        for child in node:
            walk_inline(child)

    for child in p_elem:
        walk_inline(child)

    raw_text = "".join(text_parts)
    return raw_text, display_maths, figures


def parse_docx_snapshot(
    raw_bytes: bytes,
    *,
    origin_url: str = "",
    title_override: str = "",
    filename: str = "",
    assets_out: dict[str, bytes] | None = None,
) -> dict[str, Any]:
    """Parse a Word .docx archive into a canonical web-snapshot@1 document."""
    zf, index = _open_safe_zip(raw_bytes, format_label="DOCX")
    try:
        doc_bytes = _read_zip_member(zf, index, "word/document.xml", max_bytes=MAX_TEXT_ENTRY_BYTES)
        if not doc_bytes:
            raise WebSnapshotError("DOCX 文档缺少正文文件（word/document.xml）")
        try:
            doc_root = ET.fromstring(doc_bytes)
        except ET.ParseError as error:
            raise WebSnapshotError("DOCX 正文 XML 解析失败") from error

        detected_title = _read_docx_core_title(zf, index)
        rels = _read_docx_rels(zf, index)
        numbering = _read_docx_numbering(zf, index)
        styles = _read_docx_styles(zf, index)

        body = _find_child(doc_root, "body")
        if body is None:
            raise WebSnapshotError("DOCX 文档缺少正文主体（w:body）")

        raw_blocks: list[dict[str, Any]] = []
        archived_count = [0]

        pending_list_ordered: bool | None = None
        pending_list_items: list[str] = []
        pending_code_lines: list[str] = []

        def flush_list() -> None:
            nonlocal pending_list_ordered, pending_list_items
            if pending_list_items:
                raw_blocks.append(
                    {
                        "kind": "list",
                        "ordered": bool(pending_list_ordered),
                        "items": list(pending_list_items),
                    }
                )
            pending_list_ordered = None
            pending_list_items = []

        def flush_code() -> None:
            nonlocal pending_code_lines
            if pending_code_lines:
                code = "\n".join(pending_code_lines).rstrip("\n")
                if code.strip():
                    raw_blocks.append(
                        {
                            "kind": "code_block",
                            "language": "",
                            "code": code,
                            "lines": code.split("\n"),
                        }
                    )
            pending_code_lines = []

        for child in body:
            lname = _local_name(child.tag)
            if lname == "p":
                kind, level, is_ordered, is_title_style = _classify_docx_paragraph(
                    child, styles, numbering
                )
                raw_text, display_maths, figures = _extract_docx_paragraph_content(
                    child,
                    zf=zf,
                    index=index,
                    rels=rels,
                    assets_out=assets_out,
                    archived_count=archived_count,
                )

                if kind != "list":
                    flush_list()
                if kind != "code_block":
                    flush_code()

                if kind == "code_block":
                    code_line = raw_text.rstrip("\r\n")
                    if code_line or pending_code_lines:
                        pending_code_lines.append(code_line)
                elif kind == "list":
                    item_text = normalize_whitespace(raw_text)
                    if item_text:
                        if pending_list_ordered is not None and pending_list_ordered != is_ordered:
                            flush_list()
                        pending_list_ordered = is_ordered
                        pending_list_items.append(item_text)
                else:
                    clean_text = (
                        normalize_multiline(raw_text)
                        if kind == "blockquote"
                        else normalize_whitespace(raw_text)
                    )
                    if clean_text:
                        if kind == "heading":
                            if not detected_title and (is_title_style or level == 1):
                                detected_title = clean_text
                            raw_blocks.append(
                                {"kind": "heading", "level": level, "text": clean_text}
                            )
                        elif kind == "blockquote":
                            raw_blocks.append({"kind": "blockquote", "text": clean_text})
                        else:
                            raw_blocks.append({"kind": "paragraph", "text": clean_text})

                for tex in display_maths:
                    flush_list()
                    flush_code()
                    raw_blocks.append({"kind": "math_block", "tex": tex})

                for fig in figures:
                    flush_list()
                    flush_code()
                    raw_blocks.append(fig)

            elif lname == "tbl":
                flush_list()
                flush_code()
                parsed_rows: list[list[str]] = []
                for tr in child:
                    if _local_name(tr.tag) != "tr":
                        continue
                    row_cells: list[str] = []
                    for tc in tr:
                        if _local_name(tc.tag) != "tc":
                            continue
                        cell_parts: list[str] = []
                        for sub in tc:
                            if _local_name(sub.tag) == "p":
                                p_txt, p_maths, _ = _extract_docx_paragraph_content(
                                    sub,
                                    zf=zf,
                                    index=index,
                                    rels=rels,
                                    assets_out=assets_out,
                                    archived_count=archived_count,
                                )
                                piece = normalize_whitespace(p_txt)
                                if piece:
                                    cell_parts.append(piece)
                                for m_tex in p_maths:
                                    cell_parts.append(f"${m_tex}$")
                        row_cells.append(" ".join(cell_parts).strip())
                    if any(cell for cell in row_cells):
                        parsed_rows.append(row_cells)
                if parsed_rows:
                    if len(parsed_rows) > 1:
                        headers, rows = parsed_rows[0], parsed_rows[1:]
                    else:
                        headers, rows = [], parsed_rows
                    raw_blocks.append({"kind": "table", "headers": headers, "rows": rows})

        flush_list()
        flush_code()
    finally:
        zf.close()

    title = (
        title_override.strip()
        or detected_title
        or (Path(filename).stem if filename else "")
        or "未命名 Word 文档"
    )
    return build_web_snapshot(
        raw_blocks,
        title=title,
        origin_url=origin_url,
        source_format="docx",
        empty_error="未能从 DOCX 文档中提取到有效正文、公式或表格内容",
    )
