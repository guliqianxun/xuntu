"""寻之's memory: which of the reader's words it brings back, in what order, and what it keeps."""

from __future__ import annotations

import io
import json
import sqlite3
import time
from contextlib import closing
from datetime import date, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from xuntu import main
from xuntu.core import xunzhi_memory
from xuntu.knowledge import recall as rc
from xuntu.reader.pdf_annotations import Entity

WEEK = 7 * 86400
CST = timezone(timedelta(hours=8))


def _on(root: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> TestClient:
    library = root / name / "library"
    library.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(main, "DATA", root / name / "data")
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    return TestClient(main.app)


def _upload(client: TestClient, pages: int = 3) -> dict[str, Any]:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=600, height=800)
    out = io.BytesIO()
    writer.write(out)
    return client.post(
        "/api/papers/upload?filename=p.pdf",
        headers={"Content-Type": "application/pdf"},
        content=out.getvalue(),
    ).json()


def _note(ident: str, body: str) -> dict[str, Any]:
    return {
        "id": ident,
        "kind": "observation",
        "title": body[:20],
        "body": body,
        "attribution": "inference",
        "createdAt": time.time(),
        "source": {"page": 2},
    }


def _highlight(ident: str, comment: str, color: str = "#ffd400") -> dict[str, Any]:
    return {
        "id": ident,
        "type": "highlight",
        "text": "the paper's own words, never quoted",
        "comment": comment,
        "color": color,
        "sortIndex": "00000|00000|0",
        "position": {"pageIndex": 4 if ident == "own" else 0, "rects": [[10, 10, 50, 30]]},
    }


def _seed(client: TestClient) -> dict[str, Any]:
    """One paper with every kind of words, the reader's and not."""
    paper = _upload(client, pages=6)
    pid = paper["id"]
    guide = {
        "version": 1,
        "sourceSha256": paper["sha256"],
        "example": False,
        "framework": {"problem": "", "gap": "", "approach": "", "contribution": ""},
        "recall": "贡献在于把雷达回波和卫星红外放在同一个尺度上比较。",
        "claims": [],
        "inbox": [
            _note("own", "边界：只在沿海三百公里以内验证过，内陆不一定成立。"),
            _note("ai-inbox-1", "这是寻之起草的一条笔记，不该被引回来。"),
            _note("zotero_note_K", "在 Zotero 里写的：方法部分需要再读一遍。"),
            _note("short", "太短了"),
        ],
    }
    saved = client.put(f"/api/papers/{pid}/reading-guide", json={"base_version": 0, "guide": guide})
    assert saved.status_code == 200, saved.text

    current = client.get(f"/api/papers/{pid}/pdf-annotations").json()
    document = current["document"]
    document["annotations"] = [
        _highlight("own", "我觉得这里的假设太强，需要对照实验。"),
        _highlight("kept", "云顶亮温：Cloud top brightness temperature", color="#a28ae5"),
        _highlight("mine-purple", "紫色也可以是我自己写的解释性批注。", color="#a28ae5"),
    ]
    document["entities"] = [
        Entity(annotation_id=ident).model_dump() for ident in ("own", "kept", "mine-purple")
    ]
    put = client.put(
        f"/api/papers/{pid}/pdf-annotations",
        json={"revision": current["revision"], "document": document, "gloss_ids": ["kept"]},
    )
    assert put.status_code == 200, put.text
    assert client.put(
        f"/api/papers/{pid}/verdict",
        json={"verdict": "trash", "reason": "结论明显夸大了适用范围。"},
    ).is_success
    assert (
        client.post(
            f"/api/papers/{pid}/problems",
            json={"highlight_id": "own", "note": "这里的统计检验方法用错了。"},
        ).status_code
        == 201
    )
    # Written elsewhere, as an import, an adopted 审读 candidate, a model or an old 留 would be.
    snap = f"snap:{pid}:{paper['sha256'][:16]}"
    with closing(main.connect()) as db, db:
        rows = [
            (
                "zotero-Z1",
                "#ffd400",
                "Zotero 里的批注：这个结论值得怀疑。",
                {"annotator_id": "zotero"},
            ),
            ("model-1", "#ffd400", "模型标注员给出的说明，不该被引用。", {"annotator_id": "vlm"}),
            (
                "old-gloss",
                "#a28ae5",
                "旧的译文批注：没有标记也没有记录。",
                {"annotator_id": "local"},
            ),
        ]
        for hid, color, comment, entity in rows:
            db.execute(
                "INSERT INTO highlights (id, snapshot_id, mark_type, color, quote, comment,"
                " locator_json, sort_index, updated_at) VALUES (?, ?, 'highlight', ?, '', ?, ?, '', ?)",
                (hid, snap, color, comment, json.dumps({"entity": entity}), time.time()),
            )
        db.execute(
            "INSERT INTO paper_problems (id, paper_id, highlight_id, kind, severity, note, quote,"
            " location, created_at, updated_at) VALUES ('adopted', ?, 'model-1', '', 'doubtful',"
            " '审读模型写的理由，读者只是采纳。', '', '', ?, ?)",
            (pid, time.time(), time.time()),
        )
    return paper


def _later(monkeypatch: pytest.MonkeyPatch, days: float) -> float:
    at = time.time() + days * 86400
    clock = SimpleNamespace(time=lambda: at)
    monkeypatch.setattr(rc, "time", clock)
    monkeypatch.setattr(xunzhi_memory, "time", clock)
    return at


def _get(client: TestClient, zotero: bool = True) -> dict[str, Any]:
    got = client.get("/api/analytics/recall", params={"tz_offset": -480, "zotero": zotero})
    assert got.status_code == 200, got.text
    return got.json()


def _memory_rows() -> list[tuple[Any, ...]]:
    with closing(main.connect()) as db:
        return [
            tuple(row)
            for row in db.execute(
                "SELECT kind, key, paper_id, muted, mentioned FROM xunzhi_memory ORDER BY key"
            )
        ]


def test_only_the_readers_own_words_come_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        paper = _seed(client)
        pid = paper["id"]
        assert _get(client)["quotes"] == [], "nothing is quoted before a week has passed"
        _later(monkeypatch, 8)
        body = _get(client)
        quoted = {quote["key"]: quote for quote in body["quotes"]}
        assert set(quoted) == {
            f"note:{pid}:own",
            f"note:{pid}:zotero_note_K",
            f"synthesis:{pid}",
            f"comment:{pid}:own",
            f"comment:{pid}:mine-purple",
            f"comment:{pid}:zotero-Z1",
            f"problem:{pid}:" + next(k.split(":")[2] for k in quoted if k.startswith("problem:")),
            f"verdict:{pid}",
        }
        # Word for word, with where it was written.
        assert (
            quoted[f"note:{pid}:own"]["text"]
            == "边界：只在沿海三百公里以内验证过，内陆不一定成立。"
        )
        assert quoted[f"note:{pid}:own"]["page"] == 2
        assert quoted[f"comment:{pid}:own"]["page"] == 5
        assert quoted[f"comment:{pid}:own"]["title"] == paper["title"]
        assert quoted[f"note:{pid}:zotero_note_K"]["zotero"] is True
        assert quoted[f"comment:{pid}:zotero-Z1"]["zotero"] is True
        assert body["counts"] == {"native": 6, "zotero": 2}
        # Zotero's can be left out; they are still counted.
        no_zotero = _get(client, zotero=False)
        assert not any(quote["zotero"] for quote in no_zotero["quotes"])
        assert no_zotero["counts"] == body["counts"]
        # Reading wrote nothing.
        assert _memory_rows() == []


def test_a_day_keeps_its_passage_and_the_next_brings_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        paper = _seed(client)
        _later(monkeypatch, 8)
        first = _get(client)["quotes"]
        assert [q["key"] for q in _get(client)["quotes"]] == [q["key"] for q in first]
        shown = first[0]
        ref = {"key": shown["key"], "paper_id": paper["id"]}
        assert client.post("/api/analytics/recall/mention", json=ref).status_code == 204
        assert _get(client)["quotes"][0]["key"] == shown["key"], "still today's passage"
        _later(monkeypatch, 9)
        assert _get(client)["quotes"][0]["key"] != shown["key"], (
            "tomorrow, one not yet brought back"
        )
        # 「不再提」: never again, and no longer counted.
        assert client.post("/api/analytics/recall/mute", json=ref).status_code == 204
        after = _get(client)
        assert shown["key"] not in {q["key"] for q in after["quotes"]}
        assert sum(after["counts"].values()) == 7
        # A key that is not about this paper is refused.
        wrong = {"key": f"note:other:{shown['key']}", "paper_id": paper["id"]}
        assert client.post("/api/analytics/recall/mute", json=wrong).status_code == 404
        # 「清空它的记性」 forgets, and deletes no words.
        assert client.delete("/api/analytics/recall").status_code == 204
        assert _memory_rows() == []
        assert sum(_get(client)["counts"].values()) == 8


def test_ranking() -> None:
    today = date(2026, 12, 19)
    now = 1_800_000_000.0

    def quote(key: str, paper: str = "p", zotero: bool = False) -> rc.Quote:
        return rc.Quote(key, "note", zotero, paper, "一段足够长的读者原话", now - 30 * 86400)

    quotes = [
        quote("a"),
        quote("b", "fog"),
        quote("c"),
        quote("d"),
        quote("new", "q"),
        quote("z-new", "fog", zotero=True),
        quote("z-old", zotero=True),
    ]
    quotes.append(rc.Quote("young", "note", False, "p", "一段足够长的读者原话", now - 3600))
    midnight = 1_798_000_000.0  # long before today
    memory = {
        "a": (False, 2, midnight - 9000.0),  # brought back long ago
        "c": (False, 1, midnight - 100.0),  # brought back more recently
        "d": (True, 0, 0.0),  # 不再提
        "z-old": (False, 1, midnight - 99999.0),  # Zotero's, brought back longest ago of all
    }
    ranked = rc.rank(quotes, memory, {"fog": {"sea"}}, {"sea"}, today=today, tz=CST, now=now)
    keys = [item.key for item in ranked]
    # Never brought back first: written in 寻途 before Zotero's, and only then the category being
    # read; then the ones brought back before, 寻途's first, the one not seen for longest first.
    # Muted and too-young ones never.
    assert keys == ["b", "new", "z-new", "a", "c", "z-old"]
    # Brought back today: first, all day, Zotero's or not.
    memory["z-old"] = (False, 2, now)
    today_now = rc.rank(quotes, memory, {}, set(), today=date.fromtimestamp(now), tz=CST, now=now)
    assert today_now[0].key == "z-old"


def test_the_memory_is_capped_and_never_forgets_what_not_to_bring_back(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "m.sqlite3")) as db:
        db.execute(xunzhi_memory.CREATE_TABLE)
        for i in range(5):
            xunzhi_memory.mute(db, "quote", f"muted:{i}", "p")
        for i in range(xunzhi_memory.MEMORY_LIMIT + 5):
            xunzhi_memory.mention(db, "quote", f"q:{i:03d}", "p", at=1000.0 + i)
        keys = {row[0] for row in db.execute("SELECT key FROM xunzhi_memory")}
        # The limit counts what was brought back; the longest-unseen are forgotten first.
        assert len(keys) == xunzhi_memory.MEMORY_LIMIT + 5
        assert {f"muted:{i}" for i in range(5)} <= keys
        assert {f"q:{i:03d}" for i in range(5)}.isdisjoint(keys)
        assert "q:005" in keys
        # However many there are, a muted row is never forgotten.
        db.execute("UPDATE xunzhi_memory SET muted = 1")
        assert xunzhi_memory.forget_beyond_limit(db, limit=10) == 0
        assert db.execute("SELECT COUNT(*) FROM xunzhi_memory").fetchone()[0] == len(keys)


def _export(client: TestClient) -> bytes:
    return client.get("/api/migration/export", params={"scope": "full"}).content


def _import(client: TestClient, bundle: bytes) -> None:
    done = client.post(
        "/api/migration/import", headers={"Content-Type": "application/zip"}, content=bundle
    )
    assert done.status_code == 200, done.text


def test_the_memory_stays_on_this_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _on(tmp_path, monkeypatch, "home") as home:
        paper = _seed(home)
        pid = paper["id"]
        home.post("/api/analytics/recall/mute", json={"key": f"verdict:{pid}", "paper_id": pid})
        home.post(
            "/api/analytics/recall/mention", json={"key": f"synthesis:{pid}", "paper_id": pid}
        )
        bundle = _export(home)
        assert b"xunzhi_memory" not in bundle, "neither 提过 nor 不再提 goes into a bundle"
        report = home.get("/api/usage/export", params={"days": 30}).text
        assert "xunzhi_memory" not in report and "verdict:" not in report
        assert "结论明显夸大" not in report
    with _on(tmp_path, monkeypatch, "laptop") as laptop:
        _import(laptop, bundle)
        assert _memory_rows() == []
        laptop.post("/api/analytics/recall/mute", json={"key": f"note:{pid}:own", "paper_id": pid})
        _import(laptop, bundle)
        assert _memory_rows() == [("quote", f"note:{pid}:own", pid, 1, 0)], "left as it was"


def test_a_hand_made_zhupi_later_replaced_by_an_adopted_one_is_not_quoted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        paper = _seed(client)
        pid = paper["id"]
        problems = client.get(f"/api/papers/{pid}/critique").json()["problems"]
        [mine] = [item for item in problems if item["highlight_id"] == "own"]
        assert client.delete(f"/api/papers/{pid}/problems/{mine['id']}").is_success
        # Later the model's candidate is adopted on the same highlight: its note is the model's.
        with closing(main.connect()) as db, db:
            db.execute(
                "INSERT INTO paper_problems (id, paper_id, highlight_id, kind, severity, note,"
                " quote, location, created_at, updated_at) VALUES ('later', ?, 'own', '',"
                " 'doubtful', '审读模型写的另一段理由，读者只是采纳。', '', '', ?, ?)",
                (pid, time.time() + 3600, time.time() + 3600),
            )
        _later(monkeypatch, 9)
        assert not any(q["source"] == "problem" for q in _get(client)["quotes"])


def _kept_and_exported(client: TestClient, gloss: bool) -> dict[str, bytes]:
    """The same highlight kept from 留, saved with or without its mark, and every export."""
    paper = _upload(client, pages=6)
    pid = paper["id"]
    current = client.get(f"/api/papers/{pid}/pdf-annotations").json()
    document = current["document"]
    document["annotations"] = [_highlight("kept", "云顶亮温：Cloud top brightness temperature")]
    document["entities"] = [Entity(annotation_id="kept").model_dump()]
    body: dict[str, Any] = {"revision": current["revision"], "document": document}
    if gloss:
        body["gloss_ids"] = ["kept"]
    assert client.put(f"/api/papers/{pid}/pdf-annotations", json=body).status_code == 200
    exports = {
        "reading.json": client.get(f"/api/papers/{pid}/reading-export", params={"format": "json"}),
        "reading.md": client.get(
            f"/api/papers/{pid}/reading-export", params={"format": "markdown"}
        ),
        "canvas.json": client.get(
            f"/api/papers/{pid}/canvas-export", params={"format": "canvas_json"}
        ),
        "report.html": client.get(f"/api/papers/{pid}/canvas-export", params={"format": "html"}),
        "bibtex": client.get(f"/api/papers/{pid}/bibtex"),
    }
    for name, response in exports.items():
        assert response.status_code == 200, (name, response.text[:200])
    return {name: response.content for name, response in exports.items()}


def test_a_kept_translation_leaves_every_export_byte_for_byte_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "marked") as client:
        marked = _kept_and_exported(client, gloss=True)
        with closing(main.connect()) as db:
            kinds = {
                row[0]
                for row in db.execute("SELECT kind FROM reading_events WHERE object_id = 'kept'")
            }
        assert kinds == {"highlight", "gloss"}
    with _on(tmp_path, monkeypatch, "unmarked") as client:
        unmarked = _kept_and_exported(client, gloss=False)
    for name in marked:
        assert marked[name] == unmarked[name], name
