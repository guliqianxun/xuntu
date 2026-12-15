"""审读: model findings become candidates quoted from the document; the reader adopts or dismisses."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic_ai import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from xuntu import main
from xuntu.knowledge import critique_review

ARTICLE = """
<html><body><article><h1>Synthetic method</h1>
<p>We add a third loss term weighted by lambda = 0.3 and clip the output at 40.</p>
<p>The model beats every baseline on our new benchmark split.</p>
</article></body></html>
"""


def test_review_candidates_quote_the_document_and_wait_for_the_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    (tmp_path / "library").mkdir()
    asked: list[list[dict]] = []

    def fake(messages, info):
        prompt = json.loads(messages[-1].parts[-1].content)
        asked.append(prompt["checks"])
        units = prompt["units"]
        own = prompt["checks"][-1]["key"]  # the check the reader added
        loss = next(u["index"] for u in units if "third loss" in u["text"])
        split = next(u["index"] for u in units if "benchmark split" in u["text"])
        findings = [
            # Reflowed whitespace: still found in the unit, and quoted as the document has it.
            {
                "check": own,
                "source_index": loss,
                "quote": "weighted by  lambda = 0.3 and clip the output at 40",
                "reason": "为什么是 0.3 和 40？",
            },
            # A quote that is not in the unit: the unit's own text is shown instead.
            {
                "check": "sufficiency",
                "source_index": split,
                "quote": "this sentence is invented",
                "reason": "换一个划分还成立吗？",
            },
            {"check": "made_up", "source_index": loss, "quote": "", "reason": "x"},
            {"check": "clarity", "source_index": 999, "quote": "", "reason": "x"},
            {"check": own, "source_index": loss, "quote": "", "reason": "重复"},
        ]
        return ModelResponse(parts=[TextPart(json.dumps({"findings": findings}))])

    run = critique_review.review_document
    monkeypatch.setattr(
        critique_review,
        "review_document",
        lambda **kwargs: run(**{**kwargs, "model_override": FunctionModel(fake)}),
    )

    with TestClient(main.app) as client:
        paper = client.post(
            "/api/web/import-content",
            json={"content": ARTICLE, "format": "html", "title": "Synthetic method"},
        ).json()["id"]
        base = f"/api/papers/{paper}"

        # The checks are the reader's: four to start with, replaced as a whole.
        shipped = client.get("/api/review-checks").json()
        assert [check["label"] for check in shipped] == ["清晰", "可信", "相关", "充分"]
        saved = client.put(
            "/api/review-checks",
            json={"checks": [*shipped, {"label": "凭什么", "look_for": "没解释来历的数字"}]},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()[-1]["label"] == "凭什么" and saved.json()[-1]["key"]
        assert client.put("/api/review-checks", json={"checks": []}).status_code == 422

        ran = client.post(f"{base}/review")
        assert ran.status_code == 200, ran.text
        assert asked[0][-1]["look_for"] == "没解释来历的数字"
        assert ran.json()["stats"]["found"] == 2 and ran.json()["stats"]["dropped"] == 3
        first, second = ran.json()["candidates"]
        assert first["label"] == "凭什么" and second["label"] == "充分"
        assert first["quote"] == "weighted by lambda = 0.3 and clip the output at 40"
        assert "invented" not in second["quote"] and "benchmark split" in second["quote"]
        block_id = first["source"]["webAnchor"]["blockId"]
        assert first["location"] == f"段落 {block_id}"
        # A candidate is not the reader's judgement: the critique stays empty until adopted.
        assert client.get(f"{base}/critique").json()["problems"] == []
        # A candidate keeps the tag it was given when the reader drops that check.
        client.put("/api/review-checks", json={"checks": shipped})
        assert client.get(f"{base}/review").json()["candidates"][0]["label"] == "凭什么"

        # Adopting needs the highlight the reader saved for it.
        assert (
            client.post(
                f"{base}/review/{first['id']}/adopt", json={"highlight_id": "hl-1"}
            ).status_code
            == 409
        )
        block = next(
            b
            for b in client.get(f"{base}/web-snapshot").json()["blocks"]
            if b["block_id"] == block_id
        )
        start = block["text"].index(first["quote"])
        highlighted = client.put(
            f"{base}/web-highlights",
            json={
                "base_version": 0,
                "highlights": [
                    {
                        "id": "hl-1",
                        "blockId": block_id,
                        "start": start,
                        "end": start + len(first["quote"]),
                        "quote": first["quote"],
                        "color": "#ff6666",
                        "comment": "",
                    }
                ],
            },
        )
        assert highlighted.status_code == 200, highlighted.text
        adopted = client.post(f"{base}/review/{first['id']}/adopt", json={"highlight_id": "hl-1"})
        assert [c["id"] for c in adopted.json()["candidates"]] == [second["id"]]
        [problem] = client.get(f"{base}/critique").json()["problems"]
        assert problem["severity"] == "doubtful" and problem["quote"] == first["quote"]
        assert problem["note"] == "为什么是 0.3 和 40？"

        assert client.delete(f"{base}/review/{second['id']}").json()["candidates"] == []
        assert client.delete(f"{base}/review/{second['id']}").status_code == 404
        # A fresh pass replaces what was waiting; deleting the document takes its candidates.
        assert len(client.post(f"{base}/review").json()["candidates"]) == 2
        assert client.delete(base).status_code in {200, 204}
        with main.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM paper_review_suggestions").fetchone()[0] == 0
