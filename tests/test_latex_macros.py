"""Personal LaTeX macro library and the 寻之 proposal that reads author macros from arXiv."""

from __future__ import annotations

import gzip
import io
import tarfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from xuntu import main
from xuntu.agent import tools_formula
from xuntu.parsing.web_snapshot import WebSnapshotError
from xuntu.reader.latex_macros import arxiv_source_macros, extract_tex_macros

PREAMBLE = r"""
\documentclass{article}
% \newcommand{\Commented}{no}
\newcommand{\TV}{\mathrm{TV}}
\newcommand\sg[1]{\operatorname{sg}\left[#1\right]}
\newcommand{\opt}[2][x]{#1 #2}
\renewcommand*{\E}{\mathbb{E}_{\D}}
\providecommand{\D}{\mathcal{D}}
\DeclareMathOperator*{\argmax}{arg\,max}
\def\vect#1{\boldsymbol{#1}}
\def\delim#1.{#1}
\newcommand{\nested}{\frac{\{a\}}{b}}
"""


def test_extract_tex_macros_covers_the_common_forms() -> None:
    macros = extract_tex_macros(PREAMBLE, "main.tex")
    assert {name: value[0] for name, value in macros.items()} == {
        "\\TV": "\\mathrm{TV}",
        "\\sg": "\\operatorname{sg}\\left[#1\\right]",
        "\\E": "\\mathbb{E}_{\\D}",
        "\\D": "\\mathcal{D}",
        "\\argmax": "\\operatorname*{arg\\,max}",
        "\\vect": "\\boldsymbol{#1}",
        "\\nested": "\\frac{\\{a\\}}{b}",
    }
    assert macros["\\TV"][1] == "main.tex:4"


def _gzip_tar(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as archive:
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return gzip.compress(buf.getvalue())


def _opener(body: bytes, seen: list[str] | None = None):
    @contextmanager
    def open_url(url: str):
        if seen is not None:
            seen.append(url)
        yield url, io.BytesIO(body)

    return open_url


def test_arxiv_source_macros_streams_tex_and_sty_from_the_eprint() -> None:
    seen: list[str] = []
    body = _gzip_tar(
        {
            "fig.png": r"\newcommand{\Ignored}{x}" + "x" * 200_000,
            "main.tex": PREAMBLE,
            "sty/defs.sty": r"\newcommand{\KL}{D_{\mathrm{KL}}}",
        }
    )
    macros = arxiv_source_macros("2501.00002v1", opener=_opener(body, seen))
    assert seen == ["https://arxiv.org/e-print/2501.00002v1"]
    assert macros[r"\KL"] == (r"D_{\mathrm{KL}}", "sty/defs.sty:1")
    assert r"\TV" in macros and r"\Ignored" not in macros
    # A single gzipped .tex, a PDF-only submission and a broken archive.
    single = arxiv_source_macros("x", opener=_opener(gzip.compress(PREAMBLE.encode())))
    assert single[r"\TV"] == (r"\mathrm{TV}", "main.tex:4")
    assert arxiv_source_macros("x", opener=_opener(b"%PDF-1.5 ...")) == {}
    with pytest.raises(WebSnapshotError):
        arxiv_source_macros("x", opener=_opener(body[: len(body) // 2]))


ARTICLE = r"""
<html><body><article class="ltx_document"><h1>Macro paper</h1>
<p class="ltx_p">Distance <math alttext="\TV(p,q)\leq\E[\foo]" display="inline"><mi>d</mi></math> holds.</p>
</article></body></html>
"""


def test_propose_confirm_and_library_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    (tmp_path / "library").mkdir()
    monkeypatch.setattr(
        tools_formula,
        "arxiv_source_macros",
        lambda arxiv_id: extract_tex_macros(PREAMBLE, "main.tex"),
    )

    with TestClient(main.app) as client:
        paper = client.post(
            "/api/web/import-content",
            json={
                "content": ARTICLE,
                "format": "html",
                "origin_url": "https://arxiv.org/html/2501.00002v1",
            },
        ).json()
        pid = paper["id"]

        def model(messages, _info: AgentInfo):
            returned = [
                part
                for msg in messages
                for part in getattr(msg, "parts", [])
                if getattr(part, "part_kind", None) == "tool-return"
            ]
            if returned:
                return ModelResponse(parts=[TextPart(content="已生成公式宏建议。")])
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="propose_latex_macros",
                        args={
                            "paper_id": pid,
                            "guessed_macros": [
                                {"name": "\\foo", "definition": "\\mathrm{foo}"},
                                {"name": "\\TV", "definition": "ignored, source wins"},
                                {"name": "not-a-command", "definition": "x"},
                                {"name": "\\nowhere", "definition": "not in any formula"},
                            ],
                        },
                    )
                ]
            )

        monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(model))
        reply = client.post(
            "/api/agent/chat", json={"message": "公式显示红色", "current_paper_id": pid}
        )
        assert reply.status_code == 200, reply.text
        [proposal] = reply.json()["message"]["proposals"]
        assert proposal["action_type"] == "save_latex_macros"
        by_name = {m["name"]: m for m in proposal["payload"]["macros"]}
        # \E pulls in \D, which the formula never uses directly; \nowhere is not in the paper.
        assert sorted(by_name) == ["\\D", "\\E", "\\TV", "\\foo"]
        assert by_name["\\TV"]["source"] == "arxiv_source"
        assert by_name["\\TV"]["evidence"] == "arXiv:2501.00002v1 main.tex:4"
        assert by_name["\\TV"]["example"] == "\\TV(p,q)\\leq\\E[\\foo]"
        assert by_name["\\foo"]["source"] == "guess"

        # Nothing is written before confirmation.
        assert client.get("/api/latex-macros").json()["items"] == []
        confirmed = client.post(f"/api/agent/proposals/{proposal['proposal_id']}/confirm")
        assert confirmed.status_code == 200, confirmed.text

        assert client.get("/api/latex-macros/effective").json()["macros"] == {}
        effective = client.get("/api/latex-macros/effective", params={"paper_id": pid}).json()
        assert effective["macros"]["\\TV"] == "\\mathrm{TV}"

        # A global macro applies everywhere; the paper's own definition wins for that paper.
        assert (
            client.put(
                "/api/latex-macros", json={"name": "\\TV", "definition": "\\operatorname{TV}"}
            ).status_code
            == 200
        )
        assert client.get("/api/latex-macros/effective").json()["macros"] == {
            "\\TV": "\\operatorname{TV}"
        }
        effective = client.get("/api/latex-macros/effective", params={"paper_id": pid}).json()
        assert effective["macros"]["\\TV"] == "\\mathrm{TV}"

        pack = client.get("/api/latex-macros/export").json()
        assert pack == {
            "schema": "xuntu-latex-macros@1",
            "macros": {"\\TV": "\\operatorname{TV}"},
            "provenance": {"\\TV": {"source": "manual", "evidence": ""}},
        }
        client.delete("/api/latex-macros", params={"name": "\\TV"})
        assert client.get("/api/latex-macros/effective").json()["macros"] == {}
        # Provenance survives the trip, so a shared guess still reads as a guess.
        pack["macros"]["\\KL"] = "\\mathrm{KL}"
        pack["provenance"]["\\KL"] = {"source": "guess", "evidence": "寻之推测，非作者定义"}
        assert client.post("/api/latex-macros/import", json=pack).json() == {"imported": 2}
        assert client.get("/api/latex-macros/effective").json()["macros"] == pack["macros"]
        items = client.get("/api/latex-macros").json()["items"]
        sources = {r["name"]: r["source"] for r in items if r["paper_id"] == ""}
        assert sources == {"\\TV": "manual", "\\KL": "guess"}
        client.delete("/api/latex-macros", params={"name": "\\KL"})
        legacy = {"schema": "xuntu-latex-macros@1", "macros": {"\\KL": "\\mathrm{KL}"}}
        assert client.post("/api/latex-macros/import", json=legacy).json() == {"imported": 1}
        client.delete("/api/latex-macros", params={"name": "\\KL"})
        bad = {"schema": "xuntu-latex-macros@1", "macros": {"rm -rf": "x"}}
        assert client.post("/api/latex-macros/import", json=bad).status_code == 422

        # Deleting the paper removes its own macros and keeps the global ones.
        assert client.delete(f"/api/papers/{pid}").status_code in {200, 204}
        names = [
            (row["paper_id"], row["name"])
            for row in client.get("/api/latex-macros").json()["items"]
        ]
        assert names == [("", "\\TV")]
