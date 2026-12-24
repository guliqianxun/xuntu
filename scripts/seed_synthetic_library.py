"""Fill an EMPTY local xuntu instance with a small synthetic library, for hand checks and screenshots.

    uv run --frozen python scripts/seed_synthetic_library.py http://127.0.0.1:<port>

Nothing in it is a real paper: titles, authors and words are made up. What it makes:

- two categories, 「合成·观测」 and 「合成·模拟」;
- three PDFs (blank pages) and one web snapshot, with year, authors, a single-select field
  (分区) and a number field (评分);
- on the first PDF: two highlights, a 朱批 on one of them, a verdict seal, a figure, a claim and
  a note in its reading guide;
- on the web snapshot: a highlight and a locked source (锁定出处);
- a topic canvas for 「合成·观测」 with two frames, paper cards from both categories, a note and
  lines across frames, one of them 「反驳」;
- a category 「合成·大量」 of 216 more PDFs (one blank page each), with short titles and titles past
  three lines, in Chinese, English and Japanese. What only shows with many papers, or with long
  titles, shows here;
- cards on things inside papers (#54): on the first PDF also a long highlight in three languages
  with emoji, a 朱批 on it, a locked source, a formula of the reader's own, a second claim and a
  second note, long and mixed the same way; on the PDF to be deleted a highlight and a claim. A
  canvas 「合成·文内对象」 holds a card of each kind, from the PDF and from the web snapshot, with
  lines between them; the big canvas 「合成·大量画布」 holds every paper of 「合成·大量」 and those
  cards again (over 200 cards);
- lens frames (#55) on a canvas 「合成·透镜」: a time frame of paper cards; time across, the 分区
  field down; this frame's own lanes with the cards inside papers, one with a year of its own; a
  frame of 230 notes, 210 of them with no year, for its tray; 评分 across and 分区 down. 分区
  and 评分 are set on the first 120 papers of 「合成·大量」.

It refuses an instance that already has papers. It talks only to the URL it is given.
Prints the ids it made as JSON, for scripts that drive a browser afterwards.
"""

from __future__ import annotations

import io
import json
import sys
import urllib.error
import urllib.request
from typing import Any

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

BASE = sys.argv[1].rstrip("/") + "/api" if len(sys.argv) > 1 else ""


def call(
    method: str, path: str, body: Any = None, raw: bytes | None = None, ctype: str = ""
) -> Any:
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    request = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", ctype or "application/json")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            text = response.read().decode()
    except urllib.error.HTTPError as error:
        sys.exit(f"{method} {path}: {error.code} {error.read().decode()}")
    return json.loads(text) if text else None


# What the first PDF's pages show, so that crops of its figure and table are not blank (#54): a
# chart of drawn shapes where its figure is boxed, lines of text where its highlights are, a table
# on page 2 and a formula's box. PDF points, from the bottom left. Synthetic, as everything here.
DRAWN = {
    0: r"""
0.2 0.2 0.2 RG 1 w 50 130 220 180 re S
0.85 0.92 0.97 rg 60 140 40 60 re f 0.55 0.75 0.9 rg 110 140 40 110 re f
0.25 0.5 0.75 rg 160 140 40 150 re f 0.9 0.6 0.3 rg 210 140 40 90 re f
0.9 0.3 0.3 RG 2 w 70 210 m 130 260 l 180 240 l 240 290 l S
BT /F1 9 Tf 0 0 0 rg 60 300 Td (Fig. 1  Synthetic stations by season) Tj ET
BT /F1 11 Tf 0 0 0 rg 72 430 Td (Synthetic text: night-time low cloud is misjudged more often.) Tj ET
BT /F1 11 Tf 72 400 Td (Synthetic text: all samples come from one season.) Tj ET
""",
    1: r"""
BT /F1 12 Tf 0 0 0 rg 90 315 Td (dTd = T - Td <= 2 K          \(3\)) Tj ET
0 0 0 RG 1 w 72 440 448 150 re S 72 560 m 520 560 l S 72 530 m 520 530 l S
72 500 m 520 500 l S 72 470 m 520 470 l S 222 440 m 222 590 l S 372 440 m 372 590 l S
BT /F1 10 Tf 82 570 Td (Station) Tj 150 0 Td (Fog days) Tj 150 0 Td (Misjudged) Tj ET
BT /F1 10 Tf 82 540 Td (S-01) Tj 150 0 Td (12) Tj 150 0 Td (3) Tj ET
BT /F1 10 Tf 82 510 Td (S-02) Tj 150 0 Td (27) Tj 150 0 Td (9) Tj ET
BT /F1 10 Tf 82 480 Td (S-03) Tj 150 0 Td (8) Tj 150 0 Td (1) Tj ET
BT /F1 10 Tf 82 450 Td (S-04) Tj 150 0 Td (31) Tj 150 0 Td (14) Tj ET
BT /F1 9 Tf 72 600 Td (Table 1  Synthetic fog days per station) Tj ET
""",
}


def pdf(pages: int, name: str, drawn: dict[int, str] | None = None) -> bytes:
    writer = PdfWriter()
    for index in range(pages):
        page = writer.add_blank_page(width=595, height=842)
        if drawn and index in drawn:
            font = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
            )
            content = DecodedStreamObject()
            content.set_data(drawn[index].encode("latin-1"))
            page[NameObject("/Contents")] = writer._add_object(content)
    writer.add_metadata({"/Subject": name})  # identical files would be one paper
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def upload(name: str, pages: int, drawn: dict[int, str] | None = None) -> str:
    paper = call(
        "POST",
        f"/papers/upload?filename={name}&parse=false",
        raw=pdf(pages, name, drawn),
        ctype="application/pdf",
    )
    return str(paper["id"])


def org_version() -> int:
    return int(call("GET", "/organization")["version"])


def fields_version() -> int:
    return int(call("GET", "/custom-fields/schema")["version"])


ARTICLE = """<html><head><title>合成网页：观测站点日志的整理方法</title></head><body>
<h1>合成网页：观测站点日志的整理方法</h1>
<p>这是一篇为测试写的网页快照，内容全部虚构。站点日志按小时整理，缺测时段单独标出。</p>
<p>整理以后的日志可以和卫星资料对照，但对照之前要先统一时区和观测高度。</p>
<p>结论：日志整理的成本主要在人工核对，自动化只能覆盖一半左右。</p>
</body></html>"""


# Six subjects by six methods, each as a short and a long title, in three languages: 216 papers.
SUBJECTS = [
    ("海雾", "sea fog", "海霧"),
    ("低云", "low cloud", "下層雲"),
    ("逆温层", "temperature inversions", "気温逆転層"),
    ("能见度", "visibility", "視程"),
    ("沿岸降水", "coastal rain", "沿岸の降水"),
    ("海面温度", "sea surface temperature", "海面水温"),
]
METHODS = [
    ("卫星反演", "satellite retrieval", "衛星リトリーバル"),
    ("数值试验", "numerical experiments", "数値実験"),
    ("集合预报", "ensemble forecasts", "アンサンブル予報"),
    ("站点对照", "station comparison", "地点観測との比較"),
    ("误差分析", "error analysis", "誤差解析"),
    ("个例研究", "a case study", "事例解析"),
]


def many_papers() -> list[tuple[str, list[str], str]]:
    """Title, authors and year of each paper in the big category; the same every time."""
    made: list[tuple[str, list[str], str]] = []
    for i, subject in enumerate(SUBJECTS):
        for j, method in enumerate(METHODS):
            zh, en, ja = zip(subject, method, strict=True)
            year = str(1990 + (i * 7 + j * 5) % 36)
            made += [
                (f"合成：{zh[0]}的{zh[1]}", ["甲一"], year),
                (
                    f"合成：{zh[0]}的{zh[1]}在不同季节、不同下垫面和不同观测密度下的表现，"
                    f"以及它对沿岸航运、渔业和机场运行的预报业务意味着什么——基于十二个虚构站点、"
                    f"三个虚构季节的长期资料",
                    ["甲一", "乙二", "丙三", "丁四"],
                    year,
                ),
                (f"Synthetic: {en[1]} of {en[0]}", ["A. Author"], year),
                (
                    f"Synthetic: what {en[1]} can and cannot say about {en[0]} over a fictional "
                    f"coastline, with a comparison across three invented seasons, twelve invented "
                    f"stations and two invented instruments",
                    ["Alexandria Placeholder", "Bartholomew Example", "C. Sample"],
                    year,
                ),
                (f"合成：{ja[0]}の{ja[1]}", ["架空一郎"], year),
                (
                    f"合成：{ja[0]}の{ja[1]}から何がわかり何がわからないのか、架空の沿岸域における"
                    f"十二地点の観測と三つの季節の比較、および航空と漁業への予報業務に向けた"
                    f"長期資料による検討",
                    ["架空一郎", "見本花子"],
                    year,
                ),
            ]
    return made


def main() -> None:
    if not BASE:
        sys.exit(__doc__)
    papers = call("GET", "/papers")
    if papers:
        sys.exit(f"refusing to seed: {BASE} already has {len(papers)} papers")

    # Categories.
    def category(name: str) -> str:
        made = call("POST", "/collections", {"base_version": org_version(), "name": name})
        return str(next(c["id"] for c in made["collections"] if c["name"] == name))

    observe = category("合成·观测")
    simulate = category("合成·模拟")

    # Papers.
    specs = [
        ("fixture-a.pdf", "合成文献甲：沿海低云的卫星反演", ["甲一", "乙二"], "2019", observe),
        ("fixture-b.pdf", "合成文献乙：边界层逆温的数值试验", ["丙三"], "2021", simulate),
        (
            "fixture-d.pdf",
            "合成文献丁：等着被删掉的一篇",
            ["丁四", "戊五", "己六", "庚七"],
            "2017",
            simulate,
        ),
    ]
    ids: dict[str, str] = {}
    for name, title, authors, year, collection in specs:
        pid = upload(name, 3, DRAWN if name == "fixture-a.pdf" else None)
        call("PATCH", f"/papers/{pid}/metadata", {"title": title, "authors": authors, "year": year})
        call(
            "PUT",
            f"/papers/{pid}/collections",
            {"base_version": org_version(), "collection_ids": [collection]},
        )
        ids[name.split(".")[0]] = pid
    web = call(
        "POST",
        "/web/import-content",
        {"content": ARTICLE, "format": "html", "title": "合成网页：观测站点日志的整理方法"},
    )["id"]
    call("PATCH", f"/papers/{web}/metadata", {"authors": ["辛八"], "year": "2023"})
    call(
        "PUT",
        f"/papers/{web}/collections",
        {"base_version": org_version(), "collection_ids": [observe]},
    )
    ids["fixture-web"] = web

    # Custom fields: single select and number (year is the papers' own).
    call(
        "POST",
        "/fields",
        {
            "base_version": fields_version(),
            "key": "tier",
            "label": "分区",
            "value_type": "single_select",
            "options": [{"key": "q1", "label": "一区"}, {"key": "q2", "label": "二区"}],
            "display_mode": "row_meta",
        },
    )
    call(
        "POST",
        "/fields",
        {
            "base_version": fields_version(),
            "key": "score",
            "label": "评分",
            "value_type": "number",
            "display_mode": "detail_only",
        },
    )
    for key, tier, score in (
        ("fixture-a", "q1", 8),
        ("fixture-b", "q2", 6),
        ("fixture-web", "q2", 5),
    ):
        call("PUT", f"/papers/{ids[key]}/fields", {"values": {"tier": tier, "score": score}})

    # The first PDF: highlights, a 朱批, a seal, a figure, a claim and a note.
    a = ids["fixture-a"]
    snapshot = call("GET", f"/papers/{a}/pdf-annotations")
    document = snapshot["document"]
    document["annotations"] = [
        {
            "id": "fx-h1",
            "type": "highlight",
            "color": "#ffd400",
            "text": "合成高亮：低云在夜间更容易被误判",
            "comment": "这一句是夹具写的批注。",
            "sortIndex": "00000|00100|0",
            "position": {"pageIndex": 0, "rects": [[72, 420, 280, 445]]},
        },
        {
            "id": "fx-h2",
            "type": "highlight",
            "color": "#a28ae5",
            "text": "合成高亮：样本只来自一个季节",
            "comment": "",
            "sortIndex": "00001|00100|0",
            "position": {"pageIndex": 1, "rects": [[72, 300, 300, 325]]},
        },
    ]
    document["entities"] = [
        {
            "annotation_id": h["id"],
            "annotator_id": "local",
            "decision": "active",
            "status": "draft",
            "reviewer": "",
        }
        for h in document["annotations"]
    ]
    call(
        "PUT",
        f"/papers/{a}/pdf-annotations",
        {"revision": snapshot["revision"], "document": document},
    )
    call(
        "POST",
        f"/papers/{a}/problems",
        {"highlight_id": "fx-h2", "kind": "method", "note": "只用了一个季节的样本"},
    )
    call("PUT", f"/papers/{a}/verdict", {"verdict": "flawed", "reason": "样本太少（夹具）"})
    figure = call(
        "POST",
        f"/papers/{a}/materials-curation",
        {
            "kind": "figure",
            "label": "图 1",
            "title": "合成示意图",
            "page": 1,
            "rect": [40, 120, 280, 320],
        },
    )
    paper_a = next(p for p in call("GET", "/papers") if p["id"] == a)
    guide = {
        "version": 1,
        "sourceSha256": paper_a["sha256"],
        "example": False,
        "framework": {"problem": "", "gap": "", "approach": "", "contribution": ""},
        "recall": "",
        "claims": [
            {
                "id": "fx-claim-1",
                "title": "夜间误判更多",
                "statement": "合成论点：夜间的低云误判率高于白天。",
                "source": {"page": 1, "annotationId": "fx-h1"},
                "detail": "",
                "question": "",
                "formula": "",
                "reflection": "",
                "relations": [],
            }
        ],
        "inbox": [
            {
                "id": "fx-note-1",
                "kind": "observation",
                "title": "夹具笔记",
                "body": "合成笔记：换一个季节再验证一次。",
                "attribution": "inference",
                "createdAt": 1766000000,
                "source": {"page": 2},
            }
        ],
    }
    call("PUT", f"/papers/{a}/reading-guide", {"base_version": 0, "guide": guide})

    # The web snapshot: a highlight and a locked source.
    blocks = call("GET", f"/papers/{web}/web-snapshot")["blocks"]
    para = next(b for b in blocks if b["kind"] == "paragraph" and "成本" in b["text"])
    quote = "日志整理的成本主要在人工核对"
    start = para["text"].index(quote)
    call(
        "PUT",
        f"/papers/{web}/web-highlights",
        {
            "base_version": 0,
            "highlights": [
                {
                    "id": "fx-wh1",
                    "blockId": para["block_id"],
                    "start": start,
                    "end": start + len(quote),
                    "quote": quote,
                    "comment": "夹具：成本在人工。",
                }
            ],
        },
    )
    call(
        "POST",
        f"/papers/{web}/anchors/pin",
        {
            "source": {
                "page": 1,
                "quote": quote,
                "kind": "text",
                "origin": "selection",
                "webAnchor": {
                    "blockId": para["block_id"],
                    "start": start,
                    "end": start + len(quote),
                },
            }
        },
    )

    # A canvas for 「合成·观测」: two frames, cards from both categories, a note, lines.
    space = call("POST", "/topic-spaces", {"title": "合成·观测", "collection_id": observe})
    sid = space["id"]
    card = {"ref_object_id": None, "title": "", "body_markdown": "", "attrs": {}}
    canvas = call(
        "PATCH",
        f"/topic-spaces/{sid}",
        {
            "frames": {
                "upsert": [
                    {
                        "id": "fx-f1",
                        "title": "观测证据",
                        "x": 0,
                        "y": 0,
                        "width": 640,
                        "height": 380,
                    },
                    {
                        "id": "fx-f2",
                        "title": "模拟证据",
                        "x": 760,
                        "y": 0,
                        "width": 360,
                        "height": 380,
                        "color": "amber",
                    },
                ]
            },
            "items": {
                "upsert": [
                    {
                        **card,
                        "id": "fx-c1",
                        "kind": "paper",
                        "ref_paper_id": a,
                        "label": "合成文献甲：沿海低云的卫星反演",
                        "x": 40,
                        "y": 60,
                        "frame_id": "fx-f1",
                    },
                    {
                        **card,
                        "id": "fx-c2",
                        "kind": "paper",
                        "ref_paper_id": web,
                        "label": "合成网页：观测站点日志的整理方法",
                        "x": 340,
                        "y": 200,
                        "frame_id": "fx-f1",
                    },
                    {
                        **card,
                        "id": "fx-c3",
                        "kind": "paper",
                        "ref_paper_id": ids["fixture-b"],
                        "label": "合成文献乙：边界层逆温的数值试验",
                        "x": 810,
                        "y": 80,
                        "frame_id": "fx-f2",
                    },
                    {
                        **card,
                        "id": "fx-c4",
                        "kind": "paper",
                        "ref_paper_id": ids["fixture-d"],
                        "label": "合成文献丁：等着被删掉的一篇",
                        "x": 810,
                        "y": 460,
                    },
                    {
                        **card,
                        "id": "fx-n1",
                        "kind": "free",
                        "ref_paper_id": None,
                        "label": "",
                        "title": "待解",
                        "body_markdown": "夜间误判和**季节**有没有关系？",
                        "x": 380,
                        "y": 460,
                        "color": "amber",
                    },
                ]
            },
            "edges": {
                "upsert": [
                    {
                        "id": "fx-e1",
                        "from_item_id": "fx-c2",
                        "to_item_id": "fx-c1",
                        "kind": "supports",
                        "label": "",
                    },
                    {
                        "id": "fx-e2",
                        "from_item_id": "fx-c3",
                        "to_item_id": "fx-c1",
                        "kind": "refutes",
                        "label": "季节不同",
                    },
                    {
                        "id": "fx-e3",
                        "from_item_id": "fx-n1",
                        "to_item_id": "fx-c1",
                        "kind": "questions",
                        "label": "",
                    },
                    {
                        "id": "fx-e4",
                        "from_item_id": "fx-c4",
                        "to_item_id": "fx-c3",
                        "kind": "compares",
                        "label": "",
                    },
                ]
            },
        },
    )
    # The big category. Last, so what is above stays as it was for the scripts that use it.
    many = category("合成·大量")
    many_ids = []
    for n, (title, authors, year) in enumerate(many_papers()):
        pid = upload(f"many-{n:03}.pdf", 1)
        call("PATCH", f"/papers/{pid}/metadata", {"title": title, "authors": authors, "year": year})
        many_ids.append(pid)
    for start in range(0, len(many_ids), 100):
        call(
            "POST",
            "/organization/batch-memberships",
            {
                "base_version": org_version(),
                "paper_ids": many_ids[start : start + 100],
                "collection_ids": [many],
            },
        )

    objects = inside_papers(a, web, ids["fixture-d"], figure["id"])
    pointers = [
        {"kind": kind, "ref_paper_id": paper, "ref_object_id": ident}
        for kind, paper, ident in objects
    ]
    inside = call("POST", "/topic-spaces", {"title": "合成·文内对象", "collection_id": observe})
    sent = call("POST", f"/topic-spaces/{inside['id']}/items", {"items": pointers})
    by_kind = {item["id"]: item for item in sent["items"]}
    added = [by_kind[ident] for ident in sent["added"]]
    first = {}
    for item in added:
        first.setdefault(item["kind"], item["id"])
    lines = [
        ("supports", first["highlight"], first["claim"]),
        ("refutes", first["problem"], first["claim"]),
        ("illustrates", first["material"], first["claim"]),
        ("questions", first["note"], first["anchor"]),
    ]
    call(
        "PATCH",
        f"/topic-spaces/{inside['id']}",
        {
            "edges": {
                "upsert": [
                    {"id": f"fx-oe{n}", "from_item_id": a_, "to_item_id": b_, "kind": k}
                    for n, (k, a_, b_) in enumerate(lines)
                ]
            }
        },
    )
    big = call("POST", "/topic-spaces", {"title": "合成·大量画布", "collection_id": many})
    call(
        "POST",
        f"/topic-spaces/{big['id']}/items",
        {"items": [{"kind": "paper", "ref_paper_id": pid} for pid in many_ids]},
    )
    big_canvas = call("POST", f"/topic-spaces/{big['id']}/items", {"items": pointers})
    lens = lens_canvas(many, many_ids, objects)

    print(
        json.dumps(
            {
                "papers": ids,
                "collections": {"observe": observe, "simulate": simulate, "many": many},
                "figure": figure.get("id"),
                "canvas": sid,
                "cards": len(canvas["items"]),
                "object_canvas": inside["id"],
                "object_cards": len(added),
                "big_canvas": big["id"],
                "big_cards": len(big_canvas["items"]),
                "lens_canvas": lens["id"],
                "lens_cards": len(lens["items"]),
            },
            ensure_ascii=False,
        )
    )


def lens_canvas(many: str, many_ids: list[str], objects: list[tuple[str, str, str]]) -> Any:
    """「合成·透镜」 (#55): one frame of each kind of axis, its cards placed by hand inside it."""
    for n, pid in enumerate(many_ids[:120]):
        values = {"tier": "q1" if n % 3 else "q2", "score": round((n * 37 % 100) / 10, 1)}
        call("PUT", f"/papers/{pid}/fields", {"values": values})
    space = call("POST", "/topic-spaces", {"title": "合成·透镜", "collection_id": many})

    def frame(ident: str, title: str, x: float, y: float, w: float, h: float, binding: Any) -> Any:
        return {
            "id": ident,
            "title": title,
            "x": x,
            "y": y,
            "width": w,
            "height": h,
            "binding": binding,
        }

    lanes = [
        {"id": "ln-ship", "label": "船测"},
        {"id": "ln-shore", "label": "岸基廓线"},
        {"id": "ln-sat", "label": "静止卫星"},
    ]
    frames = [
        frame(
            "lf-time", "课题：按发表年份", 0, 0, 1600, 700, {"base": "axes", "x": {"kind": "time"}}
        ),
        frame(
            "lf-tier",
            "年份 × 分区",
            0,
            800,
            1600,
            800,
            {"base": "axes", "x": {"kind": "time"}, "y": {"kind": "lanes", "field": "tier"}},
        ),
        frame(
            "lf-own",
            "观测平台（这个框自己的栏）",
            1700,
            0,
            1100,
            700,
            {
                "base": "axes",
                "x": {"kind": "time", "from": 1990, "to": 2030},
                "y": {"kind": "lanes"},
                "lanes": lanes,
            },
        ),
        frame(
            "lf-tray",
            "仪器演进（大多还没有年份）",
            1700,
            800,
            1100,
            800,
            {"base": "axes", "x": {"kind": "time"}},
        ),
        frame(
            "lf-score",
            "评分 × 分区",
            0,
            1700,
            1600,
            700,
            {
                "base": "axes",
                "x": {"kind": "number", "field": "score"},
                "y": {"kind": "lanes", "field": "tier"},
            },
        ),
    ]
    items: list[dict[str, Any]] = []

    def card(ident: str, frame_id: str, x: float, y: float, **rest: Any) -> None:
        items.append({"id": ident, "x": x, "y": y, "frame_id": frame_id, **rest})

    for n, pid in enumerate(many_ids[:60]):
        card(f"lp-{n}", "lf-time", 40 + n * 24, 60 + (n * 53) % 480, kind="paper", ref_paper_id=pid)
    for n, pid in enumerate(many_ids[60:130]):
        card(
            f"lt-{n}", "lf-tier", 40 + n * 20, 860 + (n * 41) % 560, kind="paper", ref_paper_id=pid
        )
    for n, (kind, paper, ident) in enumerate(objects):
        own: dict[str, Any] = {}
        if n % 3 == 0:
            own["frame:lf-own"] = {"lane": lanes[n % 3]["id"]}
        if n % 3 == 1:
            own["frame:lf-own"] = {"lane": lanes[1]["id"]}
        if n == 1:
            own["time"] = {"from": 1998, "to": 1998}
        attrs = {"slices": own} if own else {}
        card(
            f"lo-{n}",
            "lf-own",
            1740 + n * 30,
            60 + n * 30,
            kind=kind,
            ref_paper_id=paper,
            ref_object_id=ident,
            attrs=attrs,
        )
    words = ["探空仪", "Ceilometer 云高仪", "ライダー", "微波辐射计 🌫️", "能见度仪", "Fog collector"]
    for n in range(230):
        attrs = {"slices": {"time": {"from": 1960 + n % 60, "to": 1960 + n % 60}}} if n < 20 else {}
        card(
            f"ln-{n}",
            "lf-tray",
            1760 + (n * 13) % 900,
            860 + (n * 29) % 560,
            kind="free",
            title=f"{words[n % len(words)]} · {n}",
            attrs=attrs,
        )
    for n, pid in enumerate(many_ids[:40]):
        card(
            f"ls-{n}",
            "lf-score",
            40 + n * 30,
            1760 + (n * 47) % 480,
            kind="paper",
            ref_paper_id=pid,
        )
    return call(
        "PATCH",
        f"/topic-spaces/{space['id']}",
        {"frames": {"upsert": frames}, "items": {"upsert": items}},
    )


LONG = (
    "合成长高亮 🌊🌫️：夜间低云在卫星图上和海雾几乎分不开，"
    "Low cloud at night looks almost the same as sea fog from above, "
    "夜間の下層雲は衛星からは海霧とほとんど区別できない——"
    "所以判别要靠站点的能见度、地面温度和露点差一起看，单看一种资料会把一半的个例判错。"
)


def inside_papers(a: str, web: str, doomed: str, figure: str) -> list[tuple[str, str, str]]:
    """More things inside papers, long and mixed, for cards to point at (#54). Returns
    (kind, paper, object id) for a card of each kind, from the PDF, the web page and the PDF that
    will be deleted."""
    snapshot = call("GET", f"/papers/{a}/pdf-annotations")
    document = snapshot["document"]
    document["annotations"].append(
        {
            "id": "fx-h3",
            "type": "highlight",
            "color": "#5fb236",
            "text": LONG,
            "comment": "长批注 ✍️：三种语言混排，Mixed languages、混在一起でも読めるか。",
            "sortIndex": "00002|00100|0",
            "position": {"pageIndex": 2, "rects": [[72, 600, 520, 680]]},
        }
    )
    document["entities"].append(
        {
            "annotation_id": "fx-h3",
            "annotator_id": "local",
            "decision": "active",
            "status": "draft",
            "reviewer": "",
        }
    )
    call(
        "PUT",
        f"/papers/{a}/pdf-annotations",
        {"revision": snapshot["revision"], "document": document},
    )
    marked = call(
        "POST",
        f"/papers/{a}/problems",
        {
            "highlight_id": "fx-h3",
            "kind": "overclaim",
            "severity": "doubtful",
            "note": "一半这个数没有出处 🤔，It needs a source、出典が必要。",
        },
    )
    problems = {p["highlight_id"]: p["id"] for p in marked["problems"]}
    pinned = call(
        "POST",
        f"/papers/{a}/anchors/pin",
        {
            "source": {
                "page": 2,
                "quote": "合成锁定出处 📌：十二个站点里有三个缺测超过一个月，Three of twelve stations miss a month、三地点は欠測。",
                "kind": "text",
                "origin": "selection",
                "position": {"pageIndex": 1, "rects": [[72, 500, 400, 540]]},
            }
        },
    )
    formula = call(
        "POST",
        f"/papers/{a}/materials-curation",
        {
            "kind": "equation",
            "label": "式 (3)",
            "title": "露点差",
            "page": 2,
            "rect": [72, 300, 400, 340],
            "tex": "\\Delta T_d = T - T_d \\le 2\\,\\mathrm{K}",
        },
    )
    table = call(
        "POST",
        f"/papers/{a}/materials-curation",
        {
            "kind": "table",
            "label": "表 1",
            "title": "合成：各站雾日与误判 📊 Fog days per station",
            "page": 2,
            "rect": [66, 434, 526, 612],
        },
    )
    url = f"/papers/{a}/reading-guide"
    current = call("GET", url)
    guide = current["guide"]
    guide["claims"].append(
        {
            "id": "fx-claim-2",
            "title": "判别要多种资料一起看 🌫️ Mixed evidence",
            "statement": LONG.replace("合成长高亮 🌊🌫️", "合成长论点"),
            "source": {"page": 3, "annotationId": "fx-h3"},
            "detail": "",
            "question": "",
            "formula": "",
            "reflection": "",
            "relations": [],
        }
    )
    guide["inbox"].append(
        {
            "id": "fx-note-2",
            "kind": "question",
            "title": "还要问的 ❓ Still open、未解決",
            "body": "合成长笔记：**换季**以后结论还成立吗？Does it hold after the season turns? "
            "季節が変わっても成り立つか。再找一个虚构站点、再看一个虚构季节 🌸🍂。",
            "attribution": "question",
            "createdAt": 1766000100,
            "source": {"page": 3},
        }
    )
    call("PUT", url, {"base_version": current["version"], "guide": guide})

    # On the PDF that the screenshots delete: its cards become placeholders.
    doomed_doc = call("GET", f"/papers/{doomed}/pdf-annotations")
    document = doomed_doc["document"]
    document["annotations"] = [
        {
            "id": "fx-dh1",
            "type": "highlight",
            "color": "#ffd400",
            "text": "合成高亮：这一篇会被删掉",
            "comment": "",
            "sortIndex": "00000|00100|0",
            "position": {"pageIndex": 0, "rects": [[72, 420, 280, 445]]},
        }
    ]
    document["entities"] = [
        {
            "annotation_id": "fx-dh1",
            "annotator_id": "local",
            "decision": "active",
            "status": "draft",
            "reviewer": "",
        }
    ]
    call(
        "PUT",
        f"/papers/{doomed}/pdf-annotations",
        {"revision": doomed_doc["revision"], "document": document},
    )

    web_anchor = next(a_["id"] for a_ in call("GET", f"/papers/{web}/anchors")["anchors"])
    return [
        ("claim", a, "fx-claim-1"),
        ("claim", a, "fx-claim-2"),
        ("highlight", a, "fx-h1"),
        ("highlight", a, "fx-h3"),
        ("highlight", web, "fx-wh1"),
        ("anchor", a, pinned["anchor_id"]),
        ("anchor", web, web_anchor),
        ("material", a, figure),
        ("material", a, formula["id"]),
        ("material", a, table["id"]),
        ("problem", a, problems["fx-h2"]),
        ("problem", a, problems["fx-h3"]),
        ("note", a, "fx-note-1"),
        ("note", a, "fx-note-2"),
        ("highlight", doomed, "fx-dh1"),
    ]


if __name__ == "__main__":
    main()
