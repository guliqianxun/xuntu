"""Reading time: what the reader reports is added up per document and local day, and shown on
「足迹」; it travels with bundles, never into exports or usage statistics."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_footprints import NOW, _events, _export, _import, _on, _ts, _upload
from test_recall import _kept_and_exported

from xuntu import main
from xuntu.core import reading_time
from xuntu.knowledge import analytics
from xuntu.library import paper_batch


def _at(monkeypatch: pytest.MonkeyPatch, at: float) -> None:
    monkeypatch.setattr(paper_batch, "time", SimpleNamespace(time=lambda: at))


def _report(
    client: TestClient, pid: str, seconds: Any, tz: int = -480, day: str | None = None
) -> Any:
    query = f"tz_offset={tz}" + (f"&day={day}" if day is not None else "")
    return client.post(f"/api/papers/{pid}/reading-time?{query}", json={"seconds": seconds})


def _rows() -> list[tuple[Any, ...]]:
    with closing(main.connect()) as db:
        return [
            tuple(row)
            for row in db.execute("SELECT paper_id, day, seconds FROM reading_time ORDER BY day")
        ]


def _footprints(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(analytics, "time", SimpleNamespace(time=lambda: NOW))
    return client.get("/api/analytics/footprints", params={"tz_offset": -480}).json()


def test_reports_add_up_by_the_readers_local_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        pid = _upload(client)["id"]
        # 23:50 on the 16th in China (15:50 UTC): the reader's date, not the server's.
        late = _ts("2026-12-16", 23) + 3000
        _at(monkeypatch, late)
        assert _report(client, pid, 30).json() == {"id": pid, "day": "2026-12-16", "seconds": 30}
        assert _report(client, pid, 45, day="2026-12-16").json()["seconds"] == 75
        # Read on past midnight, the reader's action on the 17th: that day's.
        _at(monkeypatch, late + 900)
        assert _report(client, pid, 30, day="2026-12-17").json()["day"] == "2026-12-17"
        assert _rows() == [(pid, "2026-12-16", 75), (pid, "2026-12-17", 30)]
        opened = [(kind, day) for kind, _, day, _ in _events()]
        assert opened == [("open", "2026-12-16"), ("open", "2026-12-17")]


def test_time_sent_the_next_morning_stays_on_the_day_it_was_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Last action at 23:58, the laptop shut: the five minutes after it are sent at 08:00 the next
    day, named for the 16th. They stay on the 16th, its `open` too; the 17th gets no hoofprint."""
    with _on(tmp_path, monkeypatch, "one") as client:
        pid = _upload(client)["id"]
        _at(monkeypatch, _ts("2026-12-17", 8))
        done = _report(client, pid, 300, day="2026-12-16").json()
        assert done == {"id": pid, "day": "2026-12-16", "seconds": 300}
        assert _rows() == [(pid, "2026-12-16", 300)]
        [(kind, _, day, at)] = _events()
        assert (kind, day) == ("open", "2026-12-16")
        assert _ts("2026-12-16", 0) <= at < _ts("2026-12-17", 0), "on the 16th, as recorded"
        road = {d["date"]: d for d in _footprints(client, monkeypatch)["road"]["days"]}
        assert road["2026-12-16"] == {"date": "2026-12-16", "read": True, "seconds": 300}
        assert road["2026-12-17"] == {"date": "2026-12-17", "read": False, "seconds": 0}


def test_time_sent_days_later_stays_on_the_day_it_was_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Laptop shut on the 14th, opened on the 17th: the 14th keeps its time and its `open`; the
    17th gets no hoofprint for it. The last week is believed, the 10th (seven days back) too."""
    with _on(tmp_path, monkeypatch, "one") as client:
        pid = _upload(client)["id"]
        _at(monkeypatch, _ts("2026-12-17", 8))
        assert _report(client, pid, 300, day="2026-12-14").json()["day"] == "2026-12-14"
        assert _report(client, pid, 60, day="2026-12-10").json()["day"] == "2026-12-10"
        assert _rows() == [(pid, "2026-12-10", 60), (pid, "2026-12-14", 300)]
        opened = {day: at for _, _, day, at in _events()}
        assert set(opened) == {"2026-12-10", "2026-12-14"}
        assert _ts("2026-12-14", 0) <= opened["2026-12-14"] < _ts("2026-12-15", 0)
        road = {d["date"]: d for d in _footprints(client, monkeypatch)["road"]["days"]}
        assert road["2026-12-14"]["read"] and road["2026-12-14"]["seconds"] == 300
        assert not road["2026-12-17"]["read"], "no hoofprint on the day it was sent"


def test_a_day_too_far_back_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """More than seven days back: refused (the reader lets a 4xx go), never put on today."""
    with _on(tmp_path, monkeypatch, "one") as client:
        pid = _upload(client)["id"]
        _at(monkeypatch, _ts("2026-12-17", 8))
        for old in ("2026-12-09", "2025-12-16"):
            assert _report(client, pid, 300, day=old).status_code == 422, old
        assert _rows() == [] and _events() == []


def test_a_day_to_come_or_not_a_day_counts_as_today(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clocks a little apart can name tomorrow; a day missing or not a date is today."""
    with _on(tmp_path, monkeypatch, "one") as client:
        pid = _upload(client)["id"]
        _at(monkeypatch, _ts("2026-12-17", 8))
        for odd in ("2026-12-18", "2027-01-01", "2026-02-30", "yesterday", "", "x" * 300, None):
            assert _report(client, pid, 1, day=odd).json()["day"] == "2026-12-17", odd
        # In UTC it is 00:00 on the 17th: today there too.
        assert _report(client, pid, 1, tz=0, day="2026-12-17").status_code == 200
        assert _rows() == [(pid, "2026-12-17", 8)]
        assert [day for _, _, day, _ in _events()] == ["2026-12-17"]


def test_reports_are_checked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        pid = _upload(client)["id"]
        assert _report(client, "nope", 30).status_code == 404
        for bad in (0, -5, reading_time.MAX_REPORT_SECONDS + 1, 1.5, "30", None, True):
            assert _report(client, pid, bad).status_code == 422, bad
        bad_tz = client.post(f"/api/papers/{pid}/reading-time?tz_offset=721", json={"seconds": 1})
        assert bad_tz.status_code == 422
        assert _report(client, pid, reading_time.MAX_REPORT_SECONDS).status_code == 200
        assert _rows() == [(pid, _rows()[0][1], 600)]
        assert [kind for kind, *_ in _events()] == ["open"]


def test_a_document_never_reads_more_than_a_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        pid = _upload(client)["id"]
        _at(monkeypatch, _ts("2026-12-17", 12))
        for _ in range(150):
            assert _report(client, pid, 600).status_code == 200
        assert _rows() == [(pid, "2026-12-17", 86400)]
        assert _report(client, pid, 600).json()["seconds"] == 86400


def test_footprints_show_the_time_by_day_week_and_book(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        before = _footprints(client, monkeypatch)
        assert before["this_week"]["seconds"] == 0 and before["timed_since"] is not None
        first, second = _upload(client)["id"], _upload(client, pages=4)["id"]
        _at(monkeypatch, _ts("2026-12-15"))  # Tuesday
        _report(client, first, 600)
        _report(client, second, 120)
        _at(monkeypatch, _ts("2026-12-17"))
        _report(client, first, 300)
        _at(monkeypatch, _ts("2026-12-12"))  # the Saturday before: last week
        _report(client, first, 60)
        body = _footprints(client, monkeypatch)
    days = {day["date"]: day["seconds"] for day in body["road"]["days"]}
    assert days["2026-12-15"] == 720 and days["2026-12-17"] == 300 and days["2026-12-12"] == 60
    assert days["2026-12-16"] == 0
    assert body["this_week"] == {"read_days": 2, "seconds": 1020}
    assert {book["id"]: book["seconds"] for book in body["books"]} == {first: 960, second: 120}
    assert body["timed_since"] == "2026-12-12", "the earliest day counted, here before upgrading"


def test_deleting_a_document_takes_its_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        pid = _upload(client)["id"]
        _report(client, pid, 30)
        assert client.delete(f"/api/papers/{pid}").is_success
        assert _rows() == []


def _origin() -> str:
    with closing(main.connect()) as db:
        return reading_time.origin(db)[0]


def test_time_travels_in_a_bundle_and_is_never_counted_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "home") as home:
        pid = _upload(home)["id"]
        _at(monkeypatch, _ts("2026-12-17"))
        _report(home, pid, 600)
        bundle = _export(home)
        home_origin = _origin()
    with _on(tmp_path, monkeypatch, "laptop") as laptop:
        _import(laptop, bundle)
        _import(laptop, bundle)
        assert _rows() == [(pid, "2026-12-17", 600)], "restoring twice counts once"
        assert _origin() != home_origin, "each library counts as its own"
        _report(laptop, pid, 120)
        _import(laptop, bundle)
        assert _footprints(laptop, monkeypatch)["books"][0]["seconds"] == 720, "both add up"


def _exports(client: TestClient, pid: str) -> dict[str, bytes]:
    got = {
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
    return {name: response.content for name, response in got.items()}


def test_time_stays_out_of_exports_and_usage_statistics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _on(tmp_path, monkeypatch, "one") as client:
        before = _kept_and_exported(client, gloss=False)
        pid = client.get("/api/papers").json()[0]["id"]
        for _ in range(3):
            assert _report(client, pid, 30).status_code == 200
        assert _rows()[0][2] == 90
        assert _exports(client, pid) == before, "every export byte for byte the same"
        report = client.get("/api/usage/export", params={"days": 30}).text
        assert "reading-time" not in report and "reading_time" not in report
        assert "reading-annotations" in report or "pdf-annotations" in report, "others counted"
