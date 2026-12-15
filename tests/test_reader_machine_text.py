"""Machine text is derived only from verified retained files, without writes."""

import hashlib
import io
import json
import os
import zipfile
from copy import deepcopy
from pathlib import PurePosixPath
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pypdf import PdfWriter
from pypdf.generic import FloatObject, NameObject, RectangleObject

from xuntu.parsing import mineru_result
from xuntu.parsing.document import inspect_pdf
from xuntu.reader import reader_machine_text
from xuntu.reader.paper_reader import create_paper_reader_router
from xuntu.reader.reader_machine_text import (
    MachineTextConflict,
    MachineTextUnavailable,
    load_machine_text,
)


def layout():
    return {
        "_version_name": "3.4.4",
        "_backend": "hybrid",
        "_ocr_enable": False,
        "pdf_info": [
            {
                "page_idx": 0,
                "page_size": [100, 200],
                "para_blocks": [
                    {
                        "type": "text",
                        "bbox": [10, 20, 90, 40],
                        "lines": [
                            {
                                "bbox": [10, 20, 90, 40],
                                "spans": [
                                    {
                                        "type": "text",
                                        "bbox": [10, 20, 90, 40],
                                        "content": "机器识别 β text",
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
    }


def archive(members):
    # Every layout belongs to a successfully decoded result's content list.
    if not any(name.endswith("content_list.json") for name, _ in members):
        first_layout = next(
            (name for name, _ in members if name.endswith("layout.json")), "layout.json"
        )
        parent = PurePosixPath(first_layout).parent
        members = [*members, (str(parent / "content_list.json"), b"[]")]
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as result:
        for name, content in members:
            result.writestr(name, content)
    return stream.getvalue()


def retain(state, content):
    digest = hashlib.sha256(content).hexdigest()
    state.archive = state.directory / f"mineru-{digest}.zip"
    state.archive.write_bytes(content)
    state.paper.update(
        parse_artifact=state.archive.name,
        parse_provenance={
            "provider": "mineru",
            "source_sha256": state.paper["sha256"],
            "archive_sha256": digest,
            "archive_file": state.archive.name,
        },
    )


def write_pdf(state, change=None):
    writer = PdfWriter()
    page = writer.add_blank_page(width=100, height=200)
    if change:
        change(page)
    writer.write(state.pdf)
    state.paper.update(
        sha256=hashlib.sha256(state.pdf.read_bytes()).hexdigest(),
        pdf_info=inspect_pdf(state.pdf),
        page_count=1,
    )
    if "parse_provenance" in state.paper:
        state.paper["parse_provenance"]["source_sha256"] = state.paper["sha256"]


@pytest.fixture
def retained(tmp_path):
    directory = tmp_path / "paper"
    directory.mkdir()
    state = SimpleNamespace(
        data=tmp_path,
        directory=directory,
        pdf=directory / "source.pdf",
        paper={"id": "paper", "state": "ready", "parser_provider": "mineru"},
    )
    write_pdf(state)
    retain(state, archive([("result/layout.json", json.dumps(layout()).encode())]))
    return state


def load(state, **kwargs):
    return load_machine_text(state.data, state.paper, **kwargs)


def inventory(root):
    return {
        str(path.relative_to(root)): (path.stat().st_mtime_ns, path.read_bytes())
        for path in root.rglob("*")
        if path.is_file()
    }


def test_read_is_complete_immutable_and_uses_actual_pdf_geometry(retained):
    before = inventory(retained.data)
    paper = deepcopy(retained.paper)
    result = load(retained, get_paper=lambda _: deepcopy(retained.paper))
    assert inventory(retained.data) == before
    assert retained.paper == paper
    assert result["schema"] == "mineru-layout@1"
    assert result["source_sha256"] == paper["sha256"]
    assert result["archive_sha256"] == paper["parse_provenance"]["archive_sha256"]
    assert result["layout_member"] == "result/layout.json"
    assert result["origin"] == "machine" and result["ocr_enabled"] is False
    page = result["pages"][0]
    assert page["status"] == "supported"
    assert page["spans"][0]["text"] == "机器识别 β text"
    assert page["spans"][0]["pdf_rect"] == [10, 160, 90, 180]
    assert page["spans"][0]["location_precision"] == "layout_span"
    assert not (retained.data / ".xuntu-data.lock").exists()


@pytest.mark.parametrize(
    "change,reason",
    [
        (
            lambda page: setattr(page, "cropbox", RectangleObject([5, 5, 95, 195])),
            "cropped_pdf_page",
        ),
        (lambda page: page.rotate(90), "rotated_pdf_page"),
        (
            lambda page: page.__setitem__(NameObject("/UserUnit"), FloatObject(2)),
            "unsupported_pdf_user_unit",
        ),
        (
            lambda page: setattr(page, "mediabox", RectangleObject([5, 5, 105, 205])),
            "unsupported_pdf_media_box",
        ),
    ],
)
def test_actual_unusual_geometry_never_uses_metadata_defaults(retained, change, reason):
    write_pdf(retained, change)
    page = load(retained)["pages"][0]
    assert page["status"] == "unsupported"
    assert page["reason"] == reason
    assert page["spans"] == []


@pytest.mark.parametrize("target", ["pdf", "archive"])
def test_file_hash_tampering_and_missing_files_are_conflicts(retained, target):
    path = getattr(retained, target)
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(MachineTextConflict, match="SHA-256"):
        load(retained)
    path.unlink()
    with pytest.raises(MachineTextConflict):
        load(retained)


@pytest.mark.parametrize("target", ["pdf", "archive"])
def test_even_in_directory_symlinks_are_rejected(retained, target):
    path = getattr(retained, target)
    original = path.with_suffix(".original")
    path.rename(original)
    try:
        path.symlink_to(original.name)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege unavailable")
        raise
    with pytest.raises(MachineTextConflict, match="链接"):
        load(retained)


def test_read_keeps_identity_checks_when_no_follow_flag_is_unavailable(retained, monkeypatch):
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    assert load(retained)["span_count"] == 1
    original = retained.pdf.with_suffix(".original")
    retained.pdf.rename(original)
    try:
        retained.pdf.symlink_to(original.name)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege unavailable")
        raise
    with pytest.raises(MachineTextConflict, match="链接"):
        load(retained)


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.update(parse_artifact="../layout.zip"),
        lambda p: p.update(sha256="not-a-hash"),
        lambda p: p["parse_provenance"].update(source_sha256="0" * 64),
        lambda p: p["parse_provenance"].update(archive_sha256="0" * 64),
        lambda p: p["parse_provenance"].update(archive_file="other.zip"),
        lambda p: p["parse_provenance"].update(provider="other"),
        lambda p: p.update(page_count=2),
        lambda p: p["pdf_info"]["pages"][0].update(width=101),
        lambda p: p["pdf_info"]["pages"][0].update(crop_box=[0, 0, 1, 1]),
        lambda p: p.update(id="../paper"),
    ],
)
def test_active_identity_must_match_saved_and_actual_source(retained, change):
    change(retained.paper)
    with pytest.raises(MachineTextConflict):
        load(retained)


@pytest.mark.parametrize(
    "state,provider", [("imported", None), ("error", "mineru"), ("ready", "metrail")]
)
def test_no_active_mineru_result_is_explicitly_unavailable(retained, state, provider):
    retained.paper.update(state=state, parser_provider=provider)
    with pytest.raises(MachineTextUnavailable, match="尚无"):
        load(retained)


def test_absent_layout_is_unavailable_but_invalid_layout_is_conflict(retained):
    retain(retained, archive([("content_list.json", b"[]")]))
    with pytest.raises(MachineTextUnavailable, match="没有 layout.json"):
        load(retained)
    retain(retained, archive([("layout.json", b'{"pdf_info": []}')]))
    with pytest.raises(MachineTextConflict):
        load(retained)


@pytest.mark.parametrize("extra", ["../unrelated.bin", "other/layout.json", "result/LAYOUT.json"])
def test_zip_traversal_and_layout_ambiguity_are_rejected(retained, extra):
    retain(
        retained, archive([("result/layout.json", json.dumps(layout()).encode()), (extra, b"{}")])
    )
    with pytest.raises(MachineTextConflict):
        load(retained)


def test_unique_layout_must_belong_to_the_same_document(retained):
    retain(
        retained,
        archive(
            [
                ("document-a/content_list.json", b"[]"),
                ("document-b/layout.json", json.dumps(layout()).encode()),
            ]
        ),
    )
    with pytest.raises(MachineTextConflict, match="不属于同一目录"):
        load(retained)


def test_crc_of_unselected_members_is_checked(retained):
    content = archive(
        [("layout.json", json.dumps(layout()).encode()), ("asset.bin", b"ASSET_CONTENT")]
    )
    content = content.replace(b"ASSET_CONTENT", b"ASSET_TAMPER!")
    retain(retained, content)  # identity agrees: CRC is the independent ZIP check
    with pytest.raises(MachineTextConflict, match="ZIP 损坏"):
        load(retained)


@pytest.mark.parametrize(
    "limit,value", [("MAX_MEMBER_BYTES", 20), ("MAX_TOTAL_BYTES", 20), ("MAX_MEMBERS", 0)]
)
def test_shared_archive_budgets_remain_enforced(retained, monkeypatch, limit, value):
    monkeypatch.setattr(mineru_result, limit, value)
    with pytest.raises(MachineTextConflict):
        load(retained)


def test_metadata_reparse_during_loading_is_detected(retained):
    calls = 0

    def lookup(_):
        nonlocal calls
        calls += 1
        current = deepcopy(retained.paper)
        if calls == 2:
            current["parse_artifact"] = "new.zip"
        return current

    with pytest.raises(MachineTextConflict, match="读取时已改变"):
        load(retained, get_paper=lookup)
    assert calls == 2


@pytest.mark.parametrize("target", ["pdf", "archive"])
def test_source_replacement_while_decoding_is_detected(retained, monkeypatch, target):
    parse = reader_machine_text.parse_layout

    def replacing(*args, **kwargs):
        result = parse(*args, **kwargs)
        path = getattr(retained, target)
        other = path.with_suffix(".replacement")
        other.write_bytes(path.read_bytes())
        other.replace(path)  # same bytes but a different file during this read
        return result

    monkeypatch.setattr(reader_machine_text, "parse_layout", replacing)
    with pytest.raises(MachineTextConflict, match="读取时已改变"):
        load(retained)


def test_get_route_returns_layout_and_maps_availability_conflicts(retained):
    import asyncio

    drift = {"enabled": False, "reads": 0}

    def get_paper(ident):
        if ident != "paper":
            raise HTTPException(404, "论文不存在")
        paper = deepcopy(retained.paper)
        if drift["enabled"]:
            drift["reads"] += 1
            if drift["reads"] == 3:  # route lookup, loader preflight, final lookup
                paper["parse_artifact"] = "new.zip"
        return paper

    app = FastAPI()
    app.include_router(
        create_paper_reader_router(
            data_root=lambda: retained.data, get_paper=get_paper, evidence_sources=lambda _: []
        )
    )

    async def exercise():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/papers/paper/machine-text")
            assert response.status_code == 200
            assert response.json()["span_count"] == 1
            assert (await client.get("/api/papers/missing/machine-text")).status_code == 404
            retained.paper["state"] = "error"
            response = await client.get("/api/papers/paper/machine-text")
            assert response.status_code == 404 and "尚无" in response.json()["detail"]
            retained.paper["state"] = "ready"
            valid_archive = retained.archive.read_bytes()
            retain(retained, archive([("content_list.json", b"[]")]))
            response = await client.get("/api/papers/paper/machine-text")
            assert response.status_code == 404 and "没有 layout.json" in response.json()["detail"]
            retain(retained, valid_archive)
            drift["enabled"] = True
            response = await client.get("/api/papers/paper/machine-text")
            assert response.status_code == 409 and "读取时已改变" in response.json()["detail"]
            drift["enabled"] = False
            retained.archive.write_bytes(b"corrupted")
            response = await client.get("/api/papers/paper/machine-text")
            assert response.status_code == 409 and "SHA-256" in response.json()["detail"]

    asyncio.run(exercise())
