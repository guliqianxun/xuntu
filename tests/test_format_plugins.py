"""Tests for pluggable document format registry (Markdown, LaTeX, HTML) and settings gating."""

from __future__ import annotations

from fastapi.testclient import TestClient

from xuntu import main
from xuntu.knowledge.graph_synthesis import load_synthesis_sources
from xuntu.parsing.format_plugins import (
    parse_enhanced_markdown_snapshot,
    parse_latex_snapshot,
)
from xuntu.parsing.web_snapshot import load_verified_web_snapshot

SAMPLE_MARKDOWN = """---
title: "Physics-Informed Diffusion Notes"
author: Research Team
---

We study advection-diffusion dynamics with velocity field $v(x, t)$.

$$
\\frac{\\partial u}{\\partial t} + \\nabla \\cdot (v u) = D \\nabla^2 u
$$

| Model | CSI-180 | Latency |
| --- | --- | --- |
| Baseline | 0.42 | 120ms |
| PiMMNet | 0.56 | 95ms |

```python
def step(u, v, dt):
    return u - dt * div(v * u)
```
"""


SAMPLE_LATEX = r"""\documentclass{article}
\title{Unified Physics-Guided Precipitation Nowcasting}
\author{Alice \and Bob}
\begin{document}
\maketitle

% This whole-line comment should be stripped
\begin{abstract}
We combine radar and satellite observations with a learnable velocity field $v(x,t)$, achieving 15\% higher skill.
\end{abstract}

\section{Introduction}
Precipitation nowcasting requires modeling both deterministic advection and stochastic residual growth.

\subsection{Governing Equation}
\begin{equation}
\partial_t \rho + \nabla \cdot (\rho \mathbf{v}) = \epsilon \Delta \rho
\end{equation}

\begin{theorem}
Under mild Lipschitz conditions on $\mathbf{v}$, the advection operator preserves total precipitation mass.
\end{theorem}

Key properties include:
\begin{itemize}
\item Mass-conserving transport across radar and satellite channels.
\item Motion-guided denoising diffusion for sharp extremes.
\end{itemize}

\begin{table}[t]
\centering
\begin{tabular}{lcc}
\toprule
Method & CSI & RMSE \\
\midrule
DGMR & 0.41 & 1.32 \\
PiMMNet & 0.54 & 1.08 \\
\bottomrule
\end{tabular}
\caption{Quantitative evaluation on three-hour lead time.}
\end{table}

\begin{figure}[t]
\includegraphics[width=0.8\linewidth]{figs/arch.pdf}
\caption{Overview of the physics-informed multimodal architecture.}
\end{figure}
\end{document}
"""


def test_enhanced_markdown_parses_frontmatter_gfm_table_and_math():
    snap = parse_enhanced_markdown_snapshot(SAMPLE_MARKDOWN, filename="notes.md")
    assert snap["schema"] == "web-snapshot@1"
    assert snap["source_format"] == "markdown"
    assert snap["title"] == "Physics-Informed Diffusion Notes"

    kinds = [block["kind"] for block in snap["blocks"]]
    assert "paragraph" in kinds
    assert "math_block" in kinds
    assert "table" in kinds
    assert "code_block" in kinds

    table = next(b for b in snap["blocks"] if b["kind"] == "table")
    assert table["headers"] == ["Model", "CSI-180", "Latency"]
    assert table["rows"] == [["Baseline", "0.42", "120ms"], ["PiMMNet", "0.56", "95ms"]]

    # Deterministic content hash
    snap2 = parse_enhanced_markdown_snapshot(SAMPLE_MARKDOWN, filename="notes.md")
    assert snap["source_sha256"] == snap2["source_sha256"]


def test_native_latex_parser_extracts_structure_math_tables_and_figures():
    snap = parse_latex_snapshot(SAMPLE_LATEX, filename="paper.tex")
    assert snap["schema"] == "web-snapshot@1"
    assert snap["source_format"] == "latex"
    assert snap["title"] == "Unified Physics-Guided Precipitation Nowcasting"

    blocks = snap["blocks"]
    kinds = [b["kind"] for b in blocks]
    assert "heading" in kinds
    assert "blockquote" in kinds  # theorem
    assert "math_block" in kinds
    assert "list" in kinds
    assert "table" in kinds
    assert "figure" in kinds

    abstract_block = next(b for b in blocks if b["kind"] == "paragraph" and "15%" in b["text"])
    assert "$v(x,t)$" in abstract_block["text"]
    assert "whole-line comment" not in abstract_block["text"]

    theorem_block = next(b for b in blocks if b["kind"] == "blockquote")
    assert "[Theorem]" in theorem_block["text"]
    assert "preserves total precipitation mass" in theorem_block["text"]

    math_block = next(b for b in blocks if b["kind"] == "math_block")
    assert r"\nabla \cdot (\rho \mathbf{v})" in math_block["tex"]

    table = next(b for b in blocks if b["kind"] == "table")
    assert table["headers"] == ["Method", "CSI", "RMSE"]
    assert ["PiMMNet", "0.54", "1.08"] in table["rows"]
    assert "three-hour lead time" in table.get("caption", "")

    fig = next(b for b in blocks if b["kind"] == "figure")
    assert "physics-informed multimodal architecture" in fig["caption"]

    snap2 = parse_latex_snapshot(SAMPLE_LATEX, filename="paper.tex")
    assert snap["source_sha256"] == snap2["source_sha256"]


def test_format_plugins_toggle_gating_file_upload_and_graph_synthesis(tmp_path, monkeypatch):
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    with TestClient(main.app) as client:
        # 1. Default enabled plugins include markdown, latex, html
        listing = client.get("/api/format-plugins")
        assert listing.status_code == 200
        body = listing.json()
        by_id = {p["id"]: p for p in body["plugins"]}
        assert set(by_id) >= {"markdown", "latex", "html"}
        assert by_id["latex"]["enabled"] is True
        assert ".tex" in body["accept"]
        assert ".md" in body["accept"]

        # 2. Import .tex and .md directly via /api/web/import-file
        tex_resp = client.post(
            "/api/web/import-file?filename=nowcasting.tex",
            content=SAMPLE_LATEX.encode("utf-8"),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert tex_resp.status_code == 201, tex_resp.text
        tex_paper = tex_resp.json()
        assert tex_paper["media_kind"] == "web"
        assert tex_paper["source_format"] == "latex"
        assert tex_paper["filename"] == "nowcasting.tex"

        md_resp = client.post(
            "/api/web/import-file?filename=diffusion-notes.md",
            content=SAMPLE_MARKDOWN.encode("utf-8"),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert md_resp.status_code == 201, md_resp.text
        md_paper = md_resp.json()
        assert md_paper["source_format"] == "markdown"

        # Binary plugins cannot be pasted via /api/web/import-content (422)
        reject_binary_paste = client.post(
            "/api/web/import-content",
            json={"content": "raw text", "format": "epub"},
        )
        assert reject_binary_paste.status_code == 422

        # 3. Verify snapshot integrity and AI graph synthesis source loading
        loaded_tex = load_verified_web_snapshot(data, tex_paper)
        assert loaded_tex["source_sha256"] == tex_paper["sha256"]
        units = load_synthesis_sources(data, tex_paper)
        assert len(units) >= 5
        assert any(
            u.unit_id.startswith("b")
            and u.reading_source["webAnchor"]["blockId"] == u.unit_id
            and u.kind == "equation"
            and r"\nabla" in u.text
            for u in units
        )

        # 4. Disable the LaTeX plugin via /api/settings
        current = client.get("/api/settings").json()
        values = dict(current["values"])
        values["enabled_format_plugins"] = ["markdown", "html"]
        saved = client.put(
            "/api/settings",
            json={"version": current["version"], "values": values},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["values"]["enabled_format_plugins"] == ["markdown", "html"]

        updated_listing = client.get("/api/format-plugins").json()
        assert ".tex" not in updated_listing["accept"]
        assert next(p for p in updated_listing["plugins"] if p["id"] == "latex")["enabled"] is False

        # New LaTeX imports (both file and paste) must be blocked with 403
        blocked_file = client.post(
            "/api/web/import-file?filename=another.tex",
            content=SAMPLE_LATEX.encode("utf-8"),
        )
        assert blocked_file.status_code == 403

        blocked_paste = client.post(
            "/api/web/import-content",
            json={"content": SAMPLE_LATEX, "format": "latex"},
        )
        assert blocked_paste.status_code == 403

        # Existing imported .tex paper remains readable!
        existing_snap = client.get(f"/api/papers/{tex_paper['id']}/web-snapshot")
        assert existing_snap.status_code == 200
        assert existing_snap.json()["source_format"] == "latex"

        # Markdown plugin still works while LaTeX is disabled
        ok_md = client.post(
            "/api/web/import-content",
            json={"content": "# Still Active\n\nEnabled markdown works.", "format": "markdown"},
        )
        assert ok_md.status_code == 201


def test_dynamic_plugin_registration_works_without_route_hardcoding(tmp_path, monkeypatch):
    """Registering a brand-new plugin works across /format-plugins, /import-content, and /import-file."""
    from xuntu.parsing import format_plugins
    from xuntu.parsing.web_snapshot import build_web_snapshot

    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    custom_plugin = format_plugins.FormatPlugin(
        id="rst",
        name="reStructuredText",
        badge="RST",
        description="Custom test plugin",
        extensions=(".rst",),
        mime_types=("text/x-rst",),
        default_enabled=True,
        paste_placeholder="Paste RST…",
        parse=lambda text, *, origin_url="", title_override="", filename="": build_web_snapshot(
            [{"kind": "paragraph", "text": text.strip()}],
            title=title_override or "RST Doc",
            origin_url=origin_url,
            source_format="rst",
        ),
    )
    monkeypatch.setitem(format_plugins._REGISTRY, "rst", custom_plugin)

    with TestClient(main.app) as client:
        listing = client.get("/api/format-plugins").json()
        assert ".rst" in listing["accept"]
        rst_info = next(p for p in listing["plugins"] if p["id"] == "rst")
        assert rst_info["badge"] == "RST"
        assert rst_info["paste_placeholder"] == "Paste RST…"

        pasted = client.post(
            "/api/web/import-content",
            json={"content": "Hello from reStructuredText!", "format": "rst"},
        )
        assert pasted.status_code == 201, pasted.text
        assert pasted.json()["source_format"] == "rst"
        assert pasted.json()["filename"].endswith(".rst")

        uploaded = client.post(
            "/api/web/import-file?filename=notes.rst",
            content=b"Uploaded RST paragraph.",
        )
        assert uploaded.status_code == 201, uploaded.text
        assert uploaded.json()["source_format"] == "rst"
