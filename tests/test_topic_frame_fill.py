"""寻之填框 (#57): 寻之 points at excerpts, the server checks them against the source, and only what
the reader confirms is written, first as highlights on the source and then as cards in the frame.

Every test runs on its own data under tmp_path, with a stand-in model; nothing reaches a real model
or the network.
"""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pypdf import PdfWriter

from xuntu import main
from xuntu.agent import tools_topic_canvas
from xuntu.knowledge import excerpt_match, topic_spaces
from xuntu.parsing.parse_artifacts import load_verified_parse
from xuntu.parsing.source_builder import PageBlock, ParsedPage, build_canonical_artifacts
from xuntu.reader import pdf_annotations

CANVAS_TABLES = ("topic_spaces", "topic_space_frames", "topic_space_items", "topic_space_edges")


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "library").mkdir()
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setattr(main.PI_AGENT, "_model_override", None)
    with TestClient(main.app) as test_client:
        yield test_client


# --- Fixtures: a parsed PDF, an unparsed one, a web page, a canvas with a time frame -----------


def _blank_pdf(pages: int) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=600, height=800)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _paper_payload(paper_id: str) -> dict[str, Any]:
    with closing(main.connect()) as db:
        return json.loads(
            db.execute("SELECT payload FROM papers WHERE id = ?", (paper_id,)).fetchone()[0]
        )


def _save_payload(paper: dict[str, Any]) -> None:
    with closing(main.connect()) as db, db:
        db.execute("UPDATE papers SET payload = ? WHERE id = ?", (json.dumps(paper), paper["id"]))


def _upload_pdf(client: TestClient, name: str, pages: int = 2) -> dict[str, Any]:
    made = client.post(
        f"/api/papers/upload?filename={name}.pdf&parse=false",
        headers={"Content-Type": "application/pdf"},
        content=_blank_pdf(pages),
    )
    assert made.status_code in (200, 201, 202), made.text
    return made.json()


def _parse(paper_id: str, pages: list[list[tuple[str, tuple[float, float, float, float] | None]]]):
    """Gives an uploaded PDF a verified parse: per page, blocks of (text, box in points or None)."""
    paper = _paper_payload(paper_id)
    chunks, raw_structure = build_canonical_artifacts(
        pages=[
            ParsedPage(
                index=index,
                width=600.0,
                height=800.0,
                blocks=[
                    PageBlock(
                        text=text,
                        kind="paragraph",
                        bbox=(
                            {"x0": box[0], "y0": box[1], "x1": box[2], "y1": box[3]}
                            if box
                            else None
                        ),
                    )
                    for text, box in blocks
                ],
            )
            for index, blocks in enumerate(pages)
        ],
        source_sha256=paper["sha256"],
        source_name="paper.pdf",
        parser="pydantic-ai:test",
        config={},
        parser_metadata={},
        duration_ms=10,
    )
    structure = json.loads(raw_structure)
    chunk_sha = hashlib.sha256(chunks).hexdigest()
    chunk_name = f"metrail-{chunk_sha}.jsonl"
    struct_name = f"structure-{structure['snapshot_id']}.json"
    directory = main.DATA / paper_id
    (directory / chunk_name).write_bytes(chunks)
    (directory / struct_name).write_bytes(raw_structure)
    paper.update(
        state="ready",
        parser_provider="local_vlm",
        parse_artifact=chunk_name,
        structure_snapshot=structure["snapshot_id"],
        parse_provenance={
            "protocol": "metrail-source@1",
            "provider": "local_vlm",
            "source_sha256": paper["sha256"],
            "artifact_sha256": chunk_sha,
            "structure_sha256": hashlib.sha256(raw_structure).hexdigest(),
            "structure_file": struct_name,
        },
    )
    _save_payload(paper)


def _blocks(paper_id: str) -> list[dict[str, Any]]:
    return list(load_verified_parse(main.DATA, _paper_payload(paper_id)).blocks)


def _block_with(paper_id: str, words: str) -> dict[str, Any]:
    return next(b for b in _blocks(paper_id) if words in b["text"])


BOX = (60.0, 80.0, 540.0, 160.0)
PDF_TEXT = [
    [
        ("The first coastal fog radar was installed in 1998 at the northern station.", BOX),
        (
            "Between 2003 and 2009 the buoy network grew to forty units along the coast.",
            (60.0, 200.0, 540.0, 260.0),
        ),
        ("Observers counted fog days by hand before the radar came.", (60.0, 300.0, 540.0, 360.0)),
        ("This paragraph has no box on the page at all.", None),
    ],
    [
        ("On the second page the lidar replaced the ceilometer in 2015.", BOX),
        ("The record continues on the next", (60.0, 700.0, 540.0, 760.0)),
    ],
]


def _parsed_pdf(client: TestClient, name: str = "fog-radar", year: str | None = "2020") -> str:
    paper = _upload_pdf(client, name)
    _parse(paper["id"], PDF_TEXT)
    if year:
        saved = client.patch(f"/api/papers/{paper['id']}/metadata", json={"year": year})
        assert saved.status_code == 200, saved.text
    return paper["id"]


def _web(client: TestClient, year: str | None = "2021") -> str:
    made = client.post(
        "/api/web/import-content",
        json={
            "format": "markdown",
            "title": "Sea fog satellite notes",
            "content": (
                "# Satellites\n\n"
                "The night channel separated fog from low cloud after 2011 in most cases.\n\n"
                "A second instrument flew later and nobody wrote down when."
            ),
        },
    )
    assert made.status_code == 201, made.text
    paper_id = made.json()["id"]
    if year:
        saved = client.patch(f"/api/papers/{paper_id}/metadata", json={"year": year})
        assert saved.status_code == 200, saved.text
    return paper_id


def _web_block(client: TestClient, paper_id: str, words: str) -> dict[str, Any]:
    snapshot = client.get(f"/api/papers/{paper_id}/web-snapshot").json()
    return next(b for b in snapshot["blocks"] if words in json.dumps(b, ensure_ascii=False))


FRAME = {"id": "f1", "title": "仪器演进", "x": 100, "y": 100, "width": 520, "height": 360}


def _canvas(client: TestClient, **frame: Any) -> str:
    made = client.post("/api/topic-spaces", json={"title": "海雾观测"})
    assert made.status_code == 201, made.text
    space_id = made.json()["id"]
    upsert = {**FRAME, "binding": {"x": {"kind": "time"}}, **frame}
    saved = client.patch(f"/api/topic-spaces/{space_id}", json={"frames": {"upsert": [upsert]}})
    assert saved.status_code == 200, saved.text
    return space_id


# --- The stand-in model ------------------------------------------------------------------------


class Script:
    """A model that proposes the given candidates once, then answers; it records what it saw."""

    def __init__(self, candidates: list[dict[str, Any]] | None) -> None:
        self.candidates = candidates
        self.tools: list[list[str]] = []
        self.instructions: list[str] = []
        self.returned: list[Any] = []

    def __call__(self, messages: list[Any], info: AgentInfo) -> ModelResponse:
        self.tools.append(sorted(tool.name for tool in info.function_tools))
        self.instructions.append(str(info.instructions or ""))
        returns = [
            part
            for message in messages
            for part in getattr(message, "parts", [])
            if getattr(part, "part_kind", None) == "tool-return"
        ]
        if self.candidates is not None and not returns:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="propose_topic_frame_items",
                        args={"proposal_title": "观测仪器怎么换代", "candidates": self.candidates},
                    )
                ]
            )
        if returns:
            self.returned.append(returns[-1].content)
        return ModelResponse(parts=[TextPart(content="照核验的结果说明了。")])


def _ask(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    space_id: str,
    candidates: list[dict[str, Any]] | None,
    *,
    frame_id: str = "f1",
    cookie: str = "",
) -> tuple[dict[str, Any], Script]:
    script = Script(candidates)
    monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(script))
    answer = client.post(
        "/api/agent/chat",
        json={
            "message": "从文献里找能放进「仪器演进」的摘录：观测仪器",
            "topic_frame": {"space_id": space_id, "frame_id": frame_id},
        },
        headers={"cookie": cookie} if cookie else {},
    )
    assert answer.status_code == 200, answer.text
    return answer.json()["message"], script


def _proposal(message: dict[str, Any]) -> dict[str, Any]:
    (proposal,) = message["proposals"]
    assert proposal["action_type"] == "fill_topic_frame"
    return proposal


def _confirm(client: TestClient, proposal: dict[str, Any], status: int = 200, **body: Any):
    done = client.post(
        f"/api/agent/proposals/{proposal['proposal_id']}/confirm",
        **({"json": body} if body else {}),
    )
    assert done.status_code == status, done.text
    return done.json()


def _rows(table: str) -> list[dict[str, Any]]:
    with closing(main.connect()) as db:
        return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]


def _items(space_id: str) -> list[dict[str, Any]]:
    return [row for row in _rows("topic_space_items") if row["space_id"] == space_id]


def _highlights() -> list[dict[str, Any]]:
    return _rows("highlights")


def _annotation_file(paper_id: str) -> bytes:
    path = main.DATA / paper_id / "data" / "pdf_annotations.json"
    return path.read_bytes() if path.exists() else b""


def _everything(*paper_ids: str) -> tuple[Any, ...]:
    return (
        tuple(tuple(map(str, _rows(t))) for t in (*CANVAS_TABLES, "highlights")),
        tuple(_annotation_file(p) for p in paper_ids),
    )


def _good(client: TestClient, pdf: str, web: str) -> list[dict[str, Any]]:
    """Two excerpts from the parsed PDF (with years) and one from the web page (without)."""
    radar = _block_with(pdf, "radar was installed")
    night = _web_block(client, web, "night channel")
    return [
        {
            "paper_id": pdf,
            "block_id": radar["id"],
            "page": 1,
            "quote": "The first coastal fog radar was installed in 1998",
            "note": "雷达",
            "year_from": 1998,
            "year_to": 1998,
        },
        {
            "paper_id": pdf,
            "page": 2,
            "quote": "the lidar replaced the ceilometer in 2015",
            "note": "激光雷达",
            "year_from": 2015,
            "year_to": 2015,
        },
        {
            "paper_id": web,
            "block_id": night["block_id"],
            "quote": "The night channel separated fog from low cloud after 2011",
            "note": "夜间通道",
        },
    ]


def _setup(client: TestClient) -> tuple[str, str, str]:
    return _parsed_pdf(client), _web(client), _canvas(client)


# --- S1: confirmed, the excerpts land as highlights and then as cards in the frame ---------------


def test_confirmed_excerpts_become_highlights_and_cards_in_the_frame(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, web, space_id = _setup(client)
    message, _ = _ask(client, monkeypatch, space_id, _good(client, pdf, web))
    proposal = _proposal(message)
    assert [c["quote"] for c in proposal["payload"]["candidates"]] == [
        "The first coastal fog radar was installed in 1998",
        "the lidar replaced the ceilometer in 2015",
        "The night channel separated fog from low cloud after 2011",
    ]
    # Nothing is written before the reader confirms; no position is stored in the proposal.
    assert _items(space_id) == []
    assert not any("position" in c or "start" in c for c in proposal["payload"]["candidates"])

    done = _confirm(client, proposal)
    assert done["proposal"]["status"] == "executed"
    result = done["proposal"]["result"]
    assert (result["cards"], result["new_highlights"], result["reused_highlights"]) == (3, 3, 0)

    cards = _items(space_id)
    assert len(cards) == 3
    assert {card["kind"] for card in cards} == {"highlight"}
    assert {card["frame_id"] for card in cards} == {"f1"}
    for card in cards:
        assert card["title"] == card["body_markdown"] == ""
        assert "radar" not in card["attrs_json"] and "lidar" not in card["attrs_json"]
        # The hand placement is inside the frame (#55 keeps members inside their frame).
        assert FRAME["x"] <= card["x"] < FRAME["x"] + FRAME["width"]
        assert FRAME["y"] <= card["y"] < FRAME["y"] + FRAME["height"]
    times = sorted(
        json.loads(card["attrs_json"]).get("slices", {}).get("time", {}).get("from", 0)
        for card in cards
    )
    assert times == [0, 1998, 2015]
    for card in cards:
        time = json.loads(card["attrs_json"]).get("slices", {}).get("time")
        if time:
            assert set(time) == {"from", "to"}, "a year Xunzhi wrote is the card's own: no sources"

    # The highlights are on the source and read back through the canvas.
    pdf_doc = client.get(f"/api/papers/{pdf}/pdf-annotations").json()["document"]
    assert sorted(a["text"] for a in pdf_doc["annotations"]) == [
        "The first coastal fog radar was installed in 1998",
        "the lidar replaced the ceilometer in 2015",
    ]
    assert all(a["type"] == "highlight" and a["position"]["rects"] for a in pdf_doc["annotations"])
    web_saved = client.get(f"/api/papers/{web}/web-highlights").json()
    assert [h["quote"] for h in web_saved["highlights"]] == [
        "The night channel separated fog from low cloud after 2011"
    ]
    space = client.get(f"/api/topic-spaces/{space_id}").json()
    assert {item["ref"]["state"] for item in space["items"]} == {"ok"}


def test_a_card_sent_to_a_frame_without_a_place_lands_inside_it(client: TestClient) -> None:
    space_id = _canvas(client, x=2000, y=-500)
    sent = [topic_spaces.SendItem(kind="free", title=f"便签 {n}", frame_id="f1") for n in range(30)]
    with closing(main.connect()) as db, db:
        topic_spaces.send_items(db, space_id, sent)
    for card in _items(space_id):
        assert 2000 <= card["x"] < 2000 + FRAME["width"]
        assert -500 <= card["y"] < -500 + FRAME["height"]


# --- S2: what is not in the source does not come in -----------------------------------------------


def test_made_up_excerpts_are_dropped_with_their_reasons(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, web, space_id = _setup(client)
    unparsed = _upload_pdf(client, "not-parsed", pages=3)["id"]
    radar = _block_with(pdf, "radar was installed")
    boxless = _block_with(pdf, "no box on the page")
    buoys = _block_with(pdf, "buoy network")
    good = _good(client, pdf, web)[:2]
    bad = [
        {"paper_id": pdf, "page": 1, "quote": "The radar was moved to the southern island in 1999"},
        {
            "paper_id": pdf,
            "page": 2,
            "quote": "radar was installed in 1998 at the northern station",
        },
        {"paper_id": pdf, "block_id": radar["id"], "quote": "The first coastal … northern station"},
        {
            "paper_id": pdf,
            "block_id": buoys["id"],
            "quote": "grew to forty units along the coast. Observers counted fog days",
        },
        {"paper_id": unparsed, "page": 1, "quote": "Anything at all from a page never parsed"},
        {"paper_id": pdf, "block_id": boxless["id"], "quote": "This paragraph has no box"},
    ]
    message, script = _ask(client, monkeypatch, space_id, [*bad, *good])
    proposal = _proposal(message)
    assert len(proposal["payload"]["candidates"]) == 2
    assert proposal["payload"]["dropped"] == 6
    (trace,) = [t for t in message["trace"] if t["tool_name"] == "propose_topic_frame_items"]
    assert trace["summary"].startswith("核验 8 条：留下 2 条，丢掉 6 条")
    for clause in (
        "原文里找不到 1 条",
        "页码不对 1 条",
        "中间省略了原文 1 条",
        "跨段 1 条",
        "文献没解析 1 条",
        "没有位置 1 条",
    ):
        assert clause in trace["summary"], (clause, trace["detail"])
    reasons = [d["reason"] for d in trace["detail"]["dropped"]]
    assert sorted(reasons) == sorted(
        [
            "原文里找不到这段话",
            "页码不对：这段话在 p.1",
            "摘录中间省略了原文",
            "摘录跨了两段，请拆成两条",
            "这篇还没解析，摘录在原文上落不了位置",
            "这一段在原文上没有位置",
        ]
    )
    # The model is told the same, so that it can say so.
    told = json.dumps(script.returned[-1], ensure_ascii=False)
    assert "这一段在原文上没有位置" in told and "原文里找不到这段话" in told


def test_nothing_left_means_no_proposal(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    pdf, _web_id, space_id = _setup(client)
    message, _ = _ask(
        client, monkeypatch, space_id, [{"paper_id": pdf, "page": 1, "quote": "Not in it at all."}]
    )
    assert message["proposals"] == []
    (trace,) = [t for t in message["trace"] if t["tool_name"] == "propose_topic_frame_items"]
    assert trace["status"] == "error"


# --- S3: a year has to be in the excerpt ----------------------------------------------------------


def test_years_not_in_the_excerpt_are_taken_off(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, web, space_id = _setup(client)
    buoys = _block_with(pdf, "buoy network")
    candidates = [
        {
            "paper_id": pdf,
            "page": 1,
            "quote": "Observers counted fog days by hand before the radar came.",
            "year_from": 1950,
            "year_to": 1950,
        },
        {
            "paper_id": pdf,
            "block_id": buoys["id"],
            "quote": "Between 2003 and 2009 the buoy network grew",
            "year_from": 2003,
            "year_to": 2010,
        },
        {
            "paper_id": web,
            "block_id": _web_block(client, web, "night channel")["block_id"],
            "quote": "The night channel separated fog from low cloud after 2011",
            "year_from": 2011,
            "year_to": 2011,
        },
    ]
    message, _ = _ask(client, monkeypatch, space_id, candidates)
    proposal = _proposal(message)
    years = [(c["year_from"], c["year_to"]) for c in proposal["payload"]["candidates"]]
    assert years == [(None, None), (None, None), (2011, 2011)]
    (trace,) = [t for t in message["trace"] if t["tool_name"] == "propose_topic_frame_items"]
    assert "去掉年份 2 条" in trace["summary"]
    _confirm(client, proposal)
    own = [json.loads(card["attrs_json"]).get("slices") for card in _items(space_id)]
    assert sorted(map(json.dumps, own)) == sorted(
        map(json.dumps, [None, None, {"time": {"from": 2011, "to": 2011}}])
    )


# --- S4: not confirmed, nothing is written ------------------------------------------------------


def test_left_alone_or_dismissed_nothing_changes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, web, space_id = _setup(client)
    before = _everything(pdf)
    first, _ = _ask(client, monkeypatch, space_id, _good(client, pdf, web))
    assert _everything(pdf) == before
    second, _ = _ask(client, monkeypatch, space_id, _good(client, pdf, web))
    dismissed = client.post(f"/api/agent/proposals/{_proposal(second)['proposal_id']}/dismiss")
    assert dismissed.status_code == 200
    assert _everything(pdf) == before
    assert _proposal(first)["status"] == "pending"


# --- S5: the source keeps one highlight per place ------------------------------------------------


def test_the_same_place_twice_is_one_highlight_and_two_cards(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, web, space_id = _setup(client)
    twice = _good(client, pdf, web)[:1] * 2
    message, _ = _ask(client, monkeypatch, space_id, [*twice, _good(client, pdf, web)[2]])
    proposal = _proposal(message)
    assert len(proposal["payload"]["candidates"]) == 2, "the same place once in one proposal"
    _confirm(client, proposal)
    highlights = len(_highlights())
    again, _ = _ask(client, monkeypatch, space_id, _good(client, pdf, web))
    done = _confirm(client, _proposal(again))
    assert done["proposal"]["result"]["reused_highlights"] == 2
    assert len(_highlights()) == highlights + 1
    assert len(_items(space_id)) == 2 + 3


# --- S6: the agent's tables and old calls are as they were -----------------------------------------


def test_agent_tables_and_old_calls_stay_as_they_were(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(main.connect()) as db:
        columns = {
            table: [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
            for table in ("agent_sessions", "agent_messages", "agent_proposals")
        }
    assert columns == {
        "agent_sessions": ["id", "title", "created_at", "updated_at"],
        "agent_messages": [
            "id",
            "session_id",
            "role",
            "content",
            "trace_json",
            "cited_papers_json",
            "external_papers_json",
            "proposal_ids_json",
            "model_label",
            "created_at",
        ],
        "agent_proposals": [
            "id",
            "session_id",
            "action_type",
            "title",
            "summary",
            "payload_json",
            "status",
            "result_json",
            "error",
            "created_at",
            "resolved_at",
        ],
    }
    script = Script(None)
    monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(script))
    plain = client.post("/api/agent/chat", json={"message": "你好"})
    assert plain.status_code == 200, plain.text


# --- S8: the reply and the proposal follow the interface language ----------------------------------


def test_the_fill_turn_asks_for_the_interface_language(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, web, space_id = _setup(client)
    message, script = _ask(
        client, monkeypatch, space_id, _good(client, pdf, web), cookie="xuntu_locale=en"
    )
    assert "Output language" in script.instructions[0]
    assert "仪器演进" in script.instructions[0], "the frame's title is in the instructions"
    assert _proposal(message)["summary"] == "3 条摘录放进框「仪器演进」"


# --- S9: matching what the model copied against the source -----------------------------------------


@pytest.mark.parametrize(
    ("source", "quote", "kept"),
    [
        (
            "fog formed\nalong the coast",
            "fog formed along the coast",
            "fog formed\nalong the coast",
        ),
        ("fog   formed along", "fog formed along", "fog   formed along"),
        ("海雾在 春季 最常出现", "海雾在春季最常出现", "海雾在 春季 最常出现"),
        (
            "the evapo-\nration rate rose",
            "the evaporation rate rose",
            "the evapo-\nration rate rose",
        ),
        (
            "the evapo-\nration rate rose",
            "the evapo-ration rate rose",
            "the evapo-\nration rate rose",
        ),
        (
            "he said “fog is low cloud” then",
            'he said "fog is low cloud"',
            "he said “fog is low cloud”",
        ),
        ("ａｆｔｅｒ ２０１１ the radar", "after 2011 the radar", "ａｆｔｅｒ ２０１１ the radar"),
        ("雾，云，雨都记下", "雾,云,雨都记下", "雾，云，雨都记下"),
        ("the ﬁrst ﬁeld campaign", "the first field campaign", "the ﬁrst ﬁeld campaign"),
        (
            "Météo-France ran it",
            "Météo-France ran it",
            "Météo-France ran it",
        ),
        ("one two three four five", "… two three four …", "two three four"),
        ("one two three four five six", "two … five", None),
        ("海雾、低云和雨都记下了", "海雾,低云和雨都记下了", None),
        ("Fog forms over cold water", "fog forms over cold water", None),
    ],
)
def test_matching_the_source(source: str, quote: str, kept: str | None) -> None:
    found = excerpt_match.locate(source, excerpt_match.trim(quote))
    assert (source[found[0] : found[1]] if found else None) == kept


@pytest.mark.parametrize(
    ("text", "year", "kept"),
    [
        ("Fog formed at 1800 UTC", 1800, True),
        ("see arXiv:2103.01234", 2103, True),
        ("We used 1500 stations", 1500, True),
        ("at 1000 hPa", 1000, True),
        ("as shown in Figure 3", 3, True),
        ("In the 1990s", 1990, True),
        ("二十世纪九十年代", 1990, False),
        ("昭和30年", 1955, False),
        ("in 19985 samples", 1998, False),
        ("in ２０１１", 2011, True),
    ],
)
def test_a_year_is_a_number_the_excerpt_shows(text: str, year: int, kept: bool) -> None:
    """Only that the number is in the excerpt, not that it is a year: the reader judges that."""
    assert excerpt_match.number_in(text, year) is kept


# --- S10: only what stays ticked ---------------------------------------------------------------


def test_only_the_ticked_candidates_are_written(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, web, space_id = _setup(client)
    message, _ = _ask(client, monkeypatch, space_id, _good(client, pdf, web))
    proposal = _proposal(message)
    first = proposal["payload"]["candidates"][0]["id"]
    done = _confirm(client, proposal, keep=[first])
    assert done["proposal"]["result"]["cards"] == 1
    assert len(_items(space_id)) == 1
    assert len(_highlights()) == 1


# --- S11: no room, nothing written ----------------------------------------------------------------


def test_no_room_refuses_the_whole_batch(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    pdf, web, space_id = _setup(client)
    message, _ = _ask(client, monkeypatch, space_id, _good(client, pdf, web))
    before = _everything(pdf)
    monkeypatch.setattr(topic_spaces, "MAX_ITEMS", 2)
    refused = _confirm(client, _proposal(message), status=422)
    assert refused["detail"] == "这块画布最多 2 张卡，还能放 2 张"
    assert _everything(pdf) == before
    proposals = _rows("agent_proposals")
    assert [p["status"] for p in proposals] == ["failed"]


# --- S12: the frame, the canvas or the source changed before the confirmation ----------------------


@pytest.mark.parametrize("what", ["frame", "canvas", "source"])
def test_what_changed_before_confirming_refuses_the_whole_batch(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    pdf, web, space_id = _setup(client)
    message, _ = _ask(client, monkeypatch, space_id, _good(client, pdf, web))
    if what == "frame":
        client.patch(f"/api/topic-spaces/{space_id}", json={"frames": {"delete": ["f1"]}})
        said = "目标框已经删掉了，没有放"
    elif what == "canvas":
        assert client.delete(f"/api/topic-spaces/{space_id}").status_code in (200, 204)
        said = "专题画布不存在"
    else:
        _parse(pdf, [[("A different text on the first page now.", BOX)], []])
        said = "有 2 条的原文已经变了，请再找一次"
    before = _everything(pdf)
    refused = _confirm(client, _proposal(message), status=404 if what == "canvas" else 422)
    assert refused["detail"] == said
    assert _everything(pdf) == before


# --- S14: the fill turn has the library and the fill tool, and no other turn has the fill tool -----


def test_only_the_fill_turn_has_the_fill_tool(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, web, space_id = _setup(client)
    _, filling = _ask(client, monkeypatch, space_id, _good(client, pdf, web))
    library = {
        "list_library_overview",
        "search_local_library",
        "inspect_paper_detail",
        "read_paper_sections",
        "compare_local_papers",
        "propose_create_collection",
        "propose_organize_papers",
        "propose_attach_papers",
    }
    assert set(filling.tools[0]) == library | {"propose_topic_frame_items"}
    plain = Script(None)
    monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(plain))
    assert client.post("/api/agent/chat", json={"message": "找找海雾"}).status_code == 200
    assert "propose_topic_frame_items" not in plain.tools[0]
    assert len(plain.tools[0]) > len(library), "an ordinary turn keeps every other pack"


def test_a_frame_that_is_not_there_is_said_before_asking(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    space_id = _canvas(client)
    script = Script(None)
    monkeypatch.setattr(main.PI_AGENT, "_model_override", FunctionModel(script))
    answer = client.post(
        "/api/agent/chat",
        json={"message": "找", "topic_frame": {"space_id": space_id, "frame_id": "gone"}},
    )
    assert answer.status_code == 422
    assert answer.json()["detail"] == "这个框不在了：可能还没存下，或者已经删掉了"
    assert script.tools == []


# --- S16: the reader's own highlights stay as they were ---------------------------------------------


def test_highlights_already_there_stay_exactly_as_they_were(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, web, space_id = _setup(client)
    url = f"/api/papers/{pdf}/pdf-annotations"
    current = client.get(url).json()
    document = current["document"]
    mine = {
        "id": "mine-1",
        "type": "highlight",
        "text": "Observers counted fog days by hand",
        "comment": "我的批注",
        "color": "#7cc4ff",
        "position": {"pageIndex": 0, "rects": [[60, 440, 300, 500]]},
        "pageLabel": "1",
        "sortIndex": "00000|x|mine-1",
        "tags": [{"name": "手记"}],
    }
    document["annotations"].append(mine)
    document["entities"].append({"annotation_id": "mine-1", "annotator_id": "local"})
    saved = client.put(url, json={"revision": current["revision"], "document": document})
    assert saved.status_code == 200, saved.text
    web_url = f"/api/papers/{web}/web-highlights"
    block = _web_block(client, web, "second instrument")
    text = "A second instrument flew later"
    put = client.put(
        web_url,
        json={
            "base_version": 0,
            "highlights": [
                {
                    "id": "mine-web",
                    "blockId": block["block_id"],
                    "start": 0,
                    "end": len(text),
                    "quote": text,
                    "color": "#7cc4ff",
                    "comment": "网页上的批注",
                }
            ],
        },
    )
    assert put.status_code == 200, put.text
    pdf_before = {a["id"]: a for a in client.get(url).json()["document"]["annotations"]}
    entities_before = {
        e["annotation_id"]: e for e in client.get(url).json()["document"]["entities"]
    }
    web_before = [row for row in _highlights() if row["mark_type"] == "web_highlight"]
    message, _ = _ask(client, monkeypatch, space_id, _good(client, pdf, web))
    _confirm(client, _proposal(message))
    after = client.get(url).json()["document"]
    assert {a["id"]: a for a in after["annotations"] if a["id"] in pdf_before} == pdf_before
    assert {
        e["annotation_id"]: e for e in after["entities"] if e["annotation_id"] in entities_before
    } == entities_before
    web_after = {row["id"]: row for row in _highlights() if row["mark_type"] == "web_highlight"}
    for row in web_before:
        assert web_after[row["id"]] == row
    # The web version moved on: a stale page saving over it gets 409, not a silent delete.
    stale = client.put(web_url, json={"base_version": 1, "highlights": []})
    assert stale.status_code == 409


# --- S18: after a failure, asking again works and keeps one highlight per place ----------------------


@pytest.mark.parametrize("failure", ["send", "database", "file"])
def test_a_failed_confirmation_says_why_and_can_be_done_again(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    pdf, web, space_id = _setup(client)
    message, _ = _ask(client, monkeypatch, space_id, _good(client, pdf, web))
    real_send = topic_spaces.send_items
    real_save = pdf_annotations.save_workspace

    def broken_send(*args: Any, **kwargs: Any):
        if failure == "send":
            raise topic_spaces.Invalid("框不存在")
        raise sqlite3.OperationalError("database is locked")

    def broken_save(*args: Any, **kwargs: Any):
        raise OSError(13, "Permission denied", "pdf_annotations.json")

    if failure == "file":
        monkeypatch.setattr(tools_topic_canvas.pdf_annotations, "save_workspace", broken_save)
    else:
        monkeypatch.setattr(tools_topic_canvas.topic_spaces, "send_items", broken_send)
    failed = client.post(f"/api/agent/proposals/{_proposal(message)['proposal_id']}/confirm")
    assert failed.status_code in (409, 422, 503), failed.text
    detail = failed.json()["detail"]
    if failure == "file":
        assert detail == "批注文件写不进去，没有放"
    else:
        assert detail.startswith("原文上已存下 2 条高亮，卡没有放上画布：")
    assert [p["status"] for p in _rows("agent_proposals")] == ["failed"]
    assert _items(space_id) == []

    monkeypatch.setattr(tools_topic_canvas.topic_spaces, "send_items", real_send)
    monkeypatch.setattr(tools_topic_canvas.pdf_annotations, "save_workspace", real_save)
    again, _ = _ask(client, monkeypatch, space_id, _good(client, pdf, web))
    _confirm(client, _proposal(again))
    pdf_doc = client.get(f"/api/papers/{pdf}/pdf-annotations").json()["document"]
    assert len(pdf_doc["annotations"]) == 2, "the two kept from the failed try are used again"
    assert len(_items(space_id)) == 3
    assert {
        item["ref"]["state"] for item in client.get(f"/api/topic-spaces/{space_id}").json()["items"]
    } == {"ok"}


# --- Round 1 of the review ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "year", "kept"),
    [
        ("The post-1998 radar network expanded.", -1998, False),
        ("By the mid-1990s it was gone.", -1990, False),
        ("In -500 the first record.", -500, True),
        ("In −500 the first record.", -500, True),
    ],
)
def test_a_year_before_zero_needs_a_sign_of_its_own(text: str, year: int, kept: bool) -> None:
    assert excerpt_match.number_in(text, year) is kept


def test_a_canvas_whose_category_was_deleted_searches_the_whole_library(
    client: TestClient,
) -> None:
    version = client.get("/api/organization").json()["version"]
    made = client.post(
        "/api/collections", json={"base_version": version, "name": "海雾", "parent_id": None}
    )
    assert made.status_code in (200, 201), made.text
    category = next(
        c["id"]
        for c in client.get("/api/organization").json()["collections"]
        if c["name"] == "海雾"
    )
    space = client.post("/api/topic-spaces", json={"title": "海雾", "collection_id": category})
    space_id = space.json()["id"]
    client.patch(f"/api/topic-spaces/{space_id}", json={"frames": {"upsert": [FRAME]}})
    version = client.get("/api/organization").json()["version"]
    gone = client.delete(f"/api/collections/{category}?base_version={version}")
    assert gone.status_code in (200, 204), gone.text
    with closing(main.connect()) as db:
        context = tools_topic_canvas.frame_context(db, space_id, "f1")
    assert context is not None and context["collection_id"] is None
    assert "全库" in tools_topic_canvas.fill_instructions(context)


def test_a_long_stretch_of_whitespace_does_not_make_a_quote_too_long_to_confirm() -> None:
    padded = "The radar came in 1998" + " " * 2100 + "and stayed."
    unit = tools_topic_canvas.Unit("b1", 1, padded, {"pageIndex": 0, "rects": [[0, 0, 1, 1]]})
    candidate = tools_topic_canvas.FrameCandidate(
        paper_id="p1", block_id="b1", quote="The radar came in 1998 and stayed."
    )
    assert tools_topic_canvas.check(candidate, [unit], web=False) == tools_topic_canvas.LENGTH


def test_another_block_on_the_same_page_is_the_wrong_block_not_the_wrong_page() -> None:
    box = {"pageIndex": 0, "rects": [[0, 0, 1, 1]]}
    first = tools_topic_canvas.Unit("b1", 1, "The first block says nothing much.", box)
    second = tools_topic_canvas.Unit("b2", 1, "The radar came to the station in 1998.", box)
    candidate = tools_topic_canvas.FrameCandidate(
        paper_id="p1", block_id="b1", page=1, quote="The radar came to the station in 1998."
    )
    said = tools_topic_canvas.check(candidate, [first, second], web=False)
    assert said == tools_topic_canvas.WRONG_WEB_BLOCK


# --- Round 2 of the review ---------------------------------------------------------------------


def test_what_is_kept_is_checked_as_well_as_what_was_asked() -> None:
    """The model may join a line-end hyphen the source has; the kept span is what confirm checks."""
    source = "a" * 594 + "evapo-\nration"
    unit = tools_topic_canvas.Unit("b1", 1, source, {"pageIndex": 0, "rects": [[0, 0, 1, 1]]})
    asked = tools_topic_canvas.FrameCandidate(
        paper_id="p1", block_id="b1", quote="a" * 589 + "evaporation"
    )
    found = tools_topic_canvas.check(asked, [unit], web=False)
    assert found == tools_topic_canvas.LENGTH


def test_a_block_id_alone_on_the_same_page_is_the_wrong_block() -> None:
    box = {"pageIndex": 0, "rects": [[0, 0, 1, 1]]}
    first = tools_topic_canvas.Unit("b1", 1, "The first block says nothing much.", box)
    second = tools_topic_canvas.Unit("b2", 1, "The radar came to the station in 1998.", box)
    candidate = tools_topic_canvas.FrameCandidate(
        paper_id="p1", block_id="b1", quote="The radar came to the station in 1998."
    )
    said = tools_topic_canvas.check(candidate, [first, second], web=False)
    assert said == tools_topic_canvas.WRONG_WEB_BLOCK


def test_a_snapshot_that_breaks_while_writing_is_said_with_what_was_kept(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, web, space_id = _setup(client)
    message, _ = _ask(client, monkeypatch, space_id, _good(client, pdf, web))
    real = tools_topic_canvas.load_verified_web_snapshot
    calls = {"n": 0}

    def breaks_the_second_time(*args: Any, **kwargs: Any):
        calls["n"] += 1
        if calls["n"] > 1:
            raise tools_topic_canvas.WebSnapshotError("网页快照文件损坏")
        return real(*args, **kwargs)

    monkeypatch.setattr(tools_topic_canvas, "load_verified_web_snapshot", breaks_the_second_time)
    failed = client.post(f"/api/agent/proposals/{_proposal(message)['proposal_id']}/confirm")
    assert failed.status_code == 409, failed.text
    assert failed.json()["detail"] == "原文上已存下 2 条高亮，卡没有放上画布：网页快照文件损坏"
    assert _items(space_id) == []


def test_a_year_that_is_not_a_whole_number_is_left_off(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, web, space_id = _setup(client)
    message, _ = _ask(client, monkeypatch, space_id, _good(client, pdf, web)[:1])
    proposal = _proposal(message)
    with closing(main.connect()) as db, db:
        payload = json.loads(
            db.execute(
                "SELECT payload_json FROM agent_proposals WHERE id = ?", (proposal["proposal_id"],)
            ).fetchone()[0]
        )
        payload["candidates"][0].update(year_from=True, year_to=True)
        db.execute(
            "UPDATE agent_proposals SET payload_json = ? WHERE id = ?",
            (json.dumps(payload), proposal["proposal_id"]),
        )
    _confirm(client, proposal)
    (card,) = _items(space_id)
    assert json.loads(card["attrs_json"]).get("slices") is None
