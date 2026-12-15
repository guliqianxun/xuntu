"""Tests for pluggable EPUB & DOCX parsers, embedded assets, OMML math, security, and gating."""

from __future__ import annotations

import io
import struct
import zipfile
import zlib

import pytest
from fastapi.testclient import TestClient

from xuntu import main
from xuntu.knowledge.graph_synthesis import load_synthesis_sources
from xuntu.parsing.archive_formats import (
    detect_image_extension,
    parse_docx_snapshot,
    parse_epub_snapshot,
)
from xuntu.parsing.web_snapshot import WebSnapshotError, load_verified_web_snapshot


def _make_tiny_png() -> bytes:
    """Create a minimal valid 1x1 RGB PNG image using stdlib only."""
    signature = b"\x89PNG\r\n\x1a\n"

    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\x20\x80\x60")
    return signature + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


TINY_PNG = _make_tiny_png()


def _build_sample_epub() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>""",
        )
        zf.writestr(
            "OEBPS/content.opf",
            """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Deep Research Systems Handbook</dc:title>
    <dc:creator>Ada Researcher</dc:creator>
  </metadata>
  <manifest>
    <item id="ch1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch2" href="text/ch2.xhtml" media-type="application/xhtml+xml"/>
    <item id="img1" href="images/arch.png" media-type="image/png"/>
  </manifest>
  <spine>
    <itemref idref="ch1"/>
    <itemref idref="ch2"/>
  </spine>
</package>""",
        )
        zf.writestr(
            "OEBPS/text/ch1.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <head><title>Chapter 1</title></head>
  <body>
    <h1>Chapter 1: Architecture</h1>
    <p>Local-first research workbenches keep every claim grounded to immutable snapshots.</p>
    <figure>
      <img src="../images/arch.png" alt="System diagram"/>
      <figcaption>Figure 1: Content-addressed snapshot pipeline.</figcaption>
    </figure>
    <img src="../../etc/passwd" alt="Traversal attempt"/>
    <img src="../images/spoof.png" alt="Non-image payload"/>
  </body>
</html>""",
        )
        zf.writestr(
            "OEBPS/text/ch2.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <head><title>Chapter 2</title></head>
  <body>
    <h2>Chapter 2: Benchmarks</h2>
    <blockquote>Deterministic hashing guarantees tamper detection across devices.</blockquote>
    <table>
      <tr><th>Format</th><th>Verification</th></tr>
      <tr><td>EPUB</td><td>SHA-256</td></tr>
    </table>
  </body>
</html>""",
        )
        zf.writestr("OEBPS/images/arch.png", TINY_PNG)
        zf.writestr("OEBPS/images/spoof.png", b"NOT_A_REAL_PNG_FILE_CONTENT")
    return buf.getvalue()


def _build_sample_docx() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "docProps/core.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
                   xmlns:dc="http://purl.org/dc/elements/1.1/">
  <dc:title>Multimodal Nowcasting Technical Report</dc:title>
</cp:coreProperties>""",
        )
        zf.writestr(
            "word/styles.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:pPr><w:outlineLvl w:val="0"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Quote">
    <w:name w:val="Quote"/>
  </w:style>
</w:styles>""",
        )
        zf.writestr(
            "word/numbering.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:abstractNum w:abstractNumId="1">
    <w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl>
  </w:abstractNum>
  <w:abstractNum w:abstractNumId="2">
    <w:lvl w:ilvl="0"><w:numFmt w:val="decimal"/></w:lvl>
  </w:abstractNum>
  <w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>
  <w:num w:numId="2"><w:abstractNumId w:val="2"/></w:num>
</w:numbering>""",
        )
        zf.writestr(
            "word/_rels/document.xml.rels",
            """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/chart.png"/>
</Relationships>""",
        )
        zf.writestr(
            "word/document.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<w:document
    xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"
    xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
    xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
  <w:body>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
      <w:r><w:t>1. Governing Equations</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>The velocity field </w:t></w:r>
      <m:oMath>
        <m:sSub><m:e><m:r><m:t>v</m:t></m:r></m:e><m:sub><m:r><m:t>t</m:t></m:r></m:sub></m:sSub>
      </m:oMath>
      <w:r><w:t> governs radar-satellite advection.</w:t></w:r>
    </w:p>
    <w:p>
      <m:oMathPara>
        <m:oMath>
          <m:f>
            <m:num><m:r><m:t>du</m:t></m:r></m:num>
            <m:den><m:r><m:t>dt</m:t></m:r></m:den>
          </m:f>
          <m:r><m:t>=</m:t></m:r>
          <m:rad><m:e><m:r><m:t>D</m:t></m:r></m:e></m:rad>
        </m:oMath>
      </m:oMathPara>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Quote"/></w:pPr>
      <w:r><w:t>Mass conservation prevents blurred long-lead forecasts.</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>
      <w:r><w:t>Radar reflectivity input</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>
      <w:r><w:t>Satellite infrared radiance</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="2"/></w:numPr></w:pPr>
      <w:r><w:t>Step one: align grid</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="2"/></w:numPr></w:pPr>
      <w:r><w:t>Step two: diffuse residual</w:t></w:r>
    </w:p>
    <w:tbl>
      <w:tr>
        <w:tc><w:p><w:r><w:t>Metric</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>Score</w:t></w:r></w:p></w:tc>
      </w:tr>
      <w:tr>
        <w:tc><w:p><w:r><w:t>CSI-180</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>0.58</w:t></w:r></w:p></w:tc>
      </w:tr>
    </w:tbl>
    <w:p>
      <w:r>
        <w:drawing>
          <wp:docPr id="1" name="Chart 1" descr="Three-hour CSI comparison chart"/>
          <a:blip r:embed="rIdImg1"/>
        </w:drawing>
      </w:r>
    </w:p>
  </w:body>
</w:document>""",
        )
        zf.writestr("word/media/chart.png", TINY_PNG)
    return buf.getvalue()


def test_epub_parser_reads_spine_tables_and_validates_embedded_images():
    assets: dict[str, bytes] = {}
    snap = parse_epub_snapshot(_build_sample_epub(), filename="handbook.epub", assets_out=assets)
    assert snap["schema"] == "web-snapshot@1"
    assert snap["source_format"] == "epub"
    assert snap["title"] == "Deep Research Systems Handbook"

    blocks = snap["blocks"]
    kinds = [b["kind"] for b in blocks]
    assert "heading" in kinds
    assert "paragraph" in kinds
    assert "blockquote" in kinds
    assert "table" in kinds
    assert "figure" in kinds

    # Only the valid PNG image should be archived (spoofed PNG & traversal ignored)
    assert len(assets) == 1
    archived_figs = [b for b in blocks if b["kind"] == "figure" and b.get("asset_filename")]
    assert len(archived_figs) == 1
    assert archived_figs[0]["src"] == ""
    assert archived_figs[0]["asset_filename"] in assets
    assert "Content-addressed snapshot pipeline" in archived_figs[0]["caption"]
    assert detect_image_extension(assets[archived_figs[0]["asset_filename"]]) == ".png"

    # Deterministic hash
    snap2 = parse_epub_snapshot(_build_sample_epub(), filename="handbook.epub")
    assert snap["source_sha256"] == snap2["source_sha256"]


def test_docx_parser_extracts_headings_omml_math_lists_tables_and_images():
    assets: dict[str, bytes] = {}
    snap = parse_docx_snapshot(_build_sample_docx(), filename="report.docx", assets_out=assets)
    assert snap["schema"] == "web-snapshot@1"
    assert snap["source_format"] == "docx"
    assert snap["title"] == "Multimodal Nowcasting Technical Report"

    blocks = snap["blocks"]
    kinds = [b["kind"] for b in blocks]
    assert "heading" in kinds
    assert "paragraph" in kinds
    assert "math_block" in kinds
    assert "blockquote" in kinds
    assert "list" in kinds
    assert "table" in kinds
    assert "figure" in kinds

    para = next(b for b in blocks if b["kind"] == "paragraph")
    assert "$v_{t}$" in para["text"]

    math_blk = next(b for b in blocks if b["kind"] == "math_block")
    assert r"\frac{du}{dt}" in math_blk["tex"]
    assert r"\sqrt{D}" in math_blk["tex"]

    lists = [b for b in blocks if b["kind"] == "list"]
    assert len(lists) == 2
    assert lists[0]["ordered"] is False
    assert lists[1]["ordered"] is True

    table = next(b for b in blocks if b["kind"] == "table")
    assert table["headers"] == ["Metric", "Score"]
    assert table["rows"] == [["CSI-180", "0.58"]]

    assert len(assets) == 1
    fig = next(b for b in blocks if b["kind"] == "figure")
    assert fig["asset_filename"] in assets
    assert "Three-hour CSI comparison chart" in fig["caption"]


def test_archive_parsers_reject_corrupt_or_oversized_zips(monkeypatch):
    with pytest.raises(WebSnapshotError):
        parse_epub_snapshot(b"not a zip file")
    with pytest.raises(WebSnapshotError):
        parse_docx_snapshot(b"not a zip file")

    # Simulate ZIP bomb guard with lowered entry cap
    from xuntu.parsing import archive_formats

    monkeypatch.setattr(archive_formats, "MAX_ARCHIVE_ENTRIES", 2)
    with pytest.raises(WebSnapshotError, match="条目数过多"):
        parse_epub_snapshot(_build_sample_epub())


def test_epub_and_docx_api_upload_asset_serving_and_plugin_gating(tmp_path, monkeypatch):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    with TestClient(main.app) as client:
        # 1. Registry lists all 5 plugins and marks epub/docx binary + non-pasteable
        listing = client.get("/api/format-plugins").json()
        by_id = {p["id"]: p for p in listing["plugins"]}
        assert {"markdown", "latex", "html", "epub", "docx"} <= set(by_id)
        assert by_id["epub"]["is_binary"] is True
        assert by_id["epub"]["supports_paste"] is False
        assert by_id["docx"]["is_binary"] is True
        assert by_id["docx"]["supports_paste"] is False
        assert ".epub" in listing["accept"]
        assert ".docx" in listing["accept"]

        # 2. Upload EPUB & DOCX
        epub_resp = client.post(
            "/api/web/import-file?filename=handbook.epub",
            content=_build_sample_epub(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert epub_resp.status_code == 201, epub_resp.text
        epub_paper = epub_resp.json()
        assert epub_paper["source_format"] == "epub"

        docx_resp = client.post(
            "/api/web/import-file?filename=report.docx",
            content=_build_sample_docx(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert docx_resp.status_code == 201, docx_resp.text
        docx_paper = docx_resp.json()
        assert docx_paper["source_format"] == "docx"

        # 3. Verify snapshots, embedded PNG assets serving, and graph synthesis units
        for paper in (epub_paper, docx_paper):
            snap = load_verified_web_snapshot(data, paper)
            fig = next(
                b for b in snap["blocks"] if b["kind"] == "figure" and b.get("asset_filename")
            )
            asset_resp = client.get(f"/api/papers/{paper['id']}/assets/{fig['asset_filename']}")
            assert asset_resp.status_code == 200
            assert asset_resp.content == TINY_PNG
            units = load_synthesis_sources(data, paper)
            assert len(units) >= 3

        # 4. Corrupt EPUB returns 422
        bad = client.post(
            "/api/web/import-file?filename=broken.epub",
            content=b"definitely not an epub",
        )
        assert bad.status_code == 422

        # 5. Disable epub & docx via settings -> 403 on new uploads, existing stay readable
        settings = client.get("/api/settings").json()
        values = dict(settings["values"])
        values["enabled_format_plugins"] = ["markdown", "latex", "html"]
        saved = client.put("/api/settings", json={"version": settings["version"], "values": values})
        assert saved.status_code == 200

        blocked_epub = client.post(
            "/api/web/import-file?filename=blocked.epub",
            content=_build_sample_epub(),
        )
        assert blocked_epub.status_code == 403

        blocked_docx = client.post(
            "/api/web/import-file?filename=blocked.docx",
            content=_build_sample_docx(),
        )
        assert blocked_docx.status_code == 403

        # Previously imported EPUB & DOCX remain readable
        assert client.get(f"/api/papers/{epub_paper['id']}/web-snapshot").status_code == 200
        assert client.get(f"/api/papers/{docx_paper['id']}/web-snapshot").status_code == 200
