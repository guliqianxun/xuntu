from __future__ import annotations

import base64
import gzip
import hashlib
import importlib.util
import json
import urllib.error
import urllib.request
import zlib
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "publish_update_feed",
    Path(__file__).resolve().parents[1] / "scripts" / "publish_update_feed.py",
)
assert SPEC and SPEC.loader
feed_script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(feed_script)


def _installer(folder: Path, name: str, data: bytes = b"installer") -> Path:
    path = folder / name
    path.write_bytes(data)
    (folder / f"{name}.blockmap").write_bytes(gzip.compress(b'{"version":"2","files":[]}'))
    return path


def _appimage(path: Path, body: bytes = b"squashfs") -> int:
    """Lay out an AppImage the way electron-builder does: body, deflated blockmap, its size."""
    packer = zlib.compressobj(wbits=-15)
    blockmap = packer.compress(json.dumps({"version": "2", "files": []}).encode()) + packer.flush()
    path.write_bytes(body + blockmap + len(blockmap).to_bytes(4, "big"))
    return len(blockmap)


def test_feed_lists_only_this_versions_packages(tmp_path: Path) -> None:
    _installer(tmp_path, "xuntu_1.2.0-beta.1_win_x64-setup.exe")
    (tmp_path / "SHA256SUMS.txt").write_text("x", encoding="utf-8")

    feed = feed_script.build_feed("1.2.0-beta.1", tmp_path, "- 说明")

    assert feed["files"] == [
        {
            "url": "download/v1.2.0-beta.1/xuntu_1.2.0-beta.1_win_x64-setup.exe",
            "sha512": base64.b64encode(hashlib.sha512(b"installer").digest()).decode(),
            "size": 9,
        }
    ]

    (tmp_path / "xuntu_1.1.0_amd64.deb").write_bytes(b"old")
    with pytest.raises(SystemExit, match="1.1.0"):
        feed_script.build_feed("1.2.0-beta.1", tmp_path, "- 说明")


def test_feed_refuses_to_go_out_without_the_windows_installer(tmp_path: Path) -> None:
    (tmp_path / "xuntu_1.2.0_amd64.deb").write_bytes(b"deb")
    with pytest.raises(SystemExit, match="Windows"):
        feed_script.build_feed("1.2.0", tmp_path, "- 说明")


def test_windows_installer_without_its_blockmap_is_refused(tmp_path: Path) -> None:
    (tmp_path / "xuntu_1.2.0_win_x64-setup.exe").write_bytes(b"installer")
    with pytest.raises(SystemExit, match="blockmap"):
        feed_script.build_feed("1.2.0", tmp_path, "- 说明")


_GOOD_GZIP = gzip.compress(b'{"version":"2","files":[]}')


@pytest.mark.parametrize(
    "broken",
    [b"", b"not-gzip", gzip.compress(b"{"), _GOOD_GZIP[:10] + b"\xff" * 8 + _GOOD_GZIP[18:]],
    ids=["empty", "not-gzip", "not-json", "corrupt-deflate"],
)
def test_windows_installer_with_a_broken_blockmap_is_refused(tmp_path: Path, broken: bytes) -> None:
    _installer(tmp_path, "xuntu_1.2.0_win_x64-setup.exe")
    (tmp_path / "xuntu_1.2.0_win_x64-setup.exe.blockmap").write_bytes(broken)
    with pytest.raises(SystemExit, match="blockmap"):
        feed_script.build_feed("1.2.0", tmp_path, "- 说明")


def test_appimage_carries_its_embedded_blockmap_size(tmp_path: Path) -> None:
    _installer(tmp_path, "xuntu_1.2.0_win_x64-setup.exe")
    size = _appimage(tmp_path / "xuntu_1.2.0_linux_x86_64.AppImage")

    files = feed_script.build_feed("1.2.0", tmp_path, "- 说明")["files"]

    appimage = next(item for item in files if item["url"].endswith(".AppImage"))
    assert appimage["blockMapSize"] == size
    assert not any(item["url"].endswith(".blockmap") for item in files)


def test_appimage_without_an_embedded_blockmap_is_refused(tmp_path: Path) -> None:
    _installer(tmp_path, "xuntu_1.2.0_win_x64-setup.exe")
    (tmp_path / "xuntu_1.2.0_linux_x86_64.AppImage").write_bytes(b"\x00" * 64)
    with pytest.raises(SystemExit, match="blockmap"):
        feed_script.build_feed("1.2.0", tmp_path, "- 说明")


class _Response:
    def __init__(self, status: int, content_range: str | None) -> None:
        self.status = status
        self.headers = {} if content_range is None else {"Content-Range": content_range}

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_: object) -> None: ...


def _serve(monkeypatch: pytest.MonkeyPatch, answer: object) -> list[urllib.request.Request]:
    seen: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, **_: object) -> object:
        seen.append(request)
        if isinstance(answer, Exception):
            raise answer
        assert callable(answer)
        return answer(request)

    monkeypatch.setattr(feed_script.urllib.request, "urlopen", urlopen)
    return seen


def test_published_files_and_blockmaps_must_answer_a_single_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installer(tmp_path, "xuntu_1.0.0_win_x64-setup.exe")
    feed = feed_script.build_feed("1.0.0", tmp_path, "- 说明")
    sizes = {path.name: path.stat().st_size for path in tmp_path.iterdir()}
    seen = _serve(
        monkeypatch,
        lambda request: _Response(206, f"bytes 0-0/{sizes[request.full_url.rsplit('/', 1)[1]]}"),
    )

    feed_script.check_downloads(feed, tmp_path)

    assert [request.full_url for request in seen] == [
        "https://moxunzhi.com/updates/download/v1.0.0/xuntu_1.0.0_win_x64-setup.exe",
        "https://moxunzhi.com/updates/download/v1.0.0/xuntu_1.0.0_win_x64-setup.exe.blockmap",
    ]
    assert all(request.get_header("Range") == "bytes=0-0" for request in seen)
    # Cloudflare in front of moxunzhi.com answers 403 to urllib's default User-Agent.
    assert all("urllib" not in (request.get_header("User-agent") or "urllib") for request in seen)


def test_feed_checks_the_published_file_is_the_same_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installer(tmp_path, "xuntu_1.0.0_win_x64-setup.exe")
    feed = feed_script.build_feed("1.0.0", tmp_path, "- 说明")
    _serve(monkeypatch, lambda _request: _Response(206, "bytes 0-0/8"))
    with pytest.raises(SystemExit, match="不是同一个文件"):
        feed_script.check_downloads(feed, tmp_path)


def test_a_host_that_ignores_range_stops_the_feed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installer(tmp_path, "xuntu_1.0.0_win_x64-setup.exe")
    feed = feed_script.build_feed("1.0.0", tmp_path, "- 说明")
    _serve(monkeypatch, lambda _request: _Response(200, None))
    with pytest.raises(SystemExit, match="206"):
        feed_script.check_downloads(feed, tmp_path)


def test_a_missing_published_blockmap_stops_the_feed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installer(tmp_path, "xuntu_1.0.0_win_x64-setup.exe")
    feed = feed_script.build_feed("1.0.0", tmp_path, "- 说明")

    def answer(request: urllib.request.Request) -> _Response:
        if request.full_url.endswith(".blockmap"):
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", None, None)  # type: ignore[arg-type]
        return _Response(206, "bytes 0-0/9")

    seen = _serve(monkeypatch, answer)
    with pytest.raises(SystemExit, match="blockmap 返回 404"):
        feed_script.check_downloads(feed, tmp_path)
    assert len(seen) == 2, "the installer passed, the blockmap stopped it"


@pytest.mark.parametrize("content_range", [None, "bytes 0-0/*", "garbage"])
def test_an_unreadable_content_range_stops_the_feed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content_range: str | None
) -> None:
    _installer(tmp_path, "xuntu_1.0.0_win_x64-setup.exe")
    feed = feed_script.build_feed("1.0.0", tmp_path, "- 说明")
    _serve(monkeypatch, lambda _request: _Response(206, content_range))
    with pytest.raises(SystemExit, match="Content-Range"):
        feed_script.check_downloads(feed, tmp_path)


def test_main_writes_all_platform_feeds_to_custom_output_dir(tmp_path: Path) -> None:
    pkgs = tmp_path / "pkgs"
    out = tmp_path / "out"
    pkgs.mkdir()
    _installer(pkgs, "xuntu_1.2.0-beta.1_win_x64-setup.exe", b"win-bin")
    (pkgs / "xuntu_1.2.0-beta.1_amd64.deb").write_bytes(b"deb-bin")

    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text("## [1.2.0-beta.1]\n- 说明\n", encoding="utf-8")

    feed_script.main(
        [
            "1.2.0-beta.1",
            str(pkgs),
            "--output-dir",
            str(out),
            "--changelog",
            str(changelog),
            "--skip-remote-check",
        ]
    )

    for name in ("latest.yml", "latest-linux.yml", "latest-mac.yml"):
        path = out / name
        assert path.exists()
        text = path.read_text(encoding="utf-8")
        assert "1.2.0-beta.1" in text
        assert ".blockmap" not in text


_CHANGELOG = """# 更新日志

## [未发布]

### 新增
- 还没发的

## [0.2.0-beta.4] - 2026-12-18

### 新增
- **在线更新**：检查新版本。\r
- 下载安装。

## [0.2.0]

- 正式版。

## [0.2.0-beta.3] - 2026-12-15

- 更早的。
"""


def _changelog(tmp_path: Path, text: str = _CHANGELOG) -> Path:
    path = tmp_path / "CHANGELOG.md"
    path.write_bytes(text.encode("utf-8"))
    return path


def test_notes_are_the_section_of_exactly_this_version(tmp_path: Path) -> None:
    path = _changelog(tmp_path)
    assert feed_script.extract_release_notes("0.2.0-beta.4", path) == (
        "### 新增\n- **在线更新**：检查新版本。\n- 下载安装。"
    )
    # A version without a date, not mistaken for the prerelease that shares its prefix.
    assert feed_script.extract_release_notes("0.2.0", path) == "- 正式版。"
    # The last section runs to the end of the file.
    assert feed_script.extract_release_notes("0.2.0-beta.3", path) == "- 更早的。"


@pytest.mark.parametrize("version", ["0.2.0-beta", "0.2.0-beta.5", "0.2.1"])
def test_a_version_without_its_own_section_stops_the_release(tmp_path: Path, version: str) -> None:
    with pytest.raises(SystemExit, match="CHANGELOG.md"):
        feed_script.extract_release_notes(version, _changelog(tmp_path))


@pytest.mark.parametrize("version", ["未发布", "v0.2.0-beta.4", "0.2"])
def test_only_a_release_version_is_looked_up(tmp_path: Path, version: str) -> None:
    with pytest.raises(SystemExit, match="不是有效的版本号"):
        feed_script.extract_release_notes(version, _changelog(tmp_path))


def test_a_heading_with_trailing_spaces_or_a_bom_still_counts(tmp_path: Path) -> None:
    path = _changelog(
        tmp_path, "\ufeff## [0.2.0]   \n- 正式版。\n## [0.1.0] - 2026-01-01  \n- 旧\n"
    )
    assert feed_script.extract_release_notes("0.2.0", path) == "- 正式版。"
    assert feed_script.extract_release_notes("0.1.0", path) == "- 旧"


def test_a_heading_inside_a_code_block_is_neither_start_nor_end(tmp_path: Path) -> None:
    path = _changelog(
        tmp_path,
        "## [0.3.0]\n- 新\n```md\n~~~\n## [0.2.0]\n```\n~~~\n## [0.1.0]\n~~~\n- 尾\n"
        "## [0.2.0]\n- 真正的 0.2.0\n## [0.1.0]\n- 旧\n",
    )
    assert feed_script.extract_release_notes("0.3.0", path) == (
        "- 新\n```md\n~~~\n## [0.2.0]\n```\n~~~\n## [0.1.0]\n~~~\n- 尾"
    )
    assert feed_script.extract_release_notes("0.2.0", path) == "- 真正的 0.2.0"
    assert feed_script.extract_release_notes("0.1.0", path) == "- 旧"


def test_a_line_starting_with_inline_triple_backticks_is_not_a_fence(tmp_path: Path) -> None:
    path = _changelog(tmp_path, "## [0.3.0]\n```uv``` 现在默认最新\n## [0.2.0]\n- 旧\n")
    assert feed_script.extract_release_notes("0.3.0", path) == "```uv``` 现在默认最新"
    assert feed_script.extract_release_notes("0.2.0", path) == "- 旧"


@pytest.mark.parametrize("version", ["0.3.0", "0.2.0"])
def test_an_unclosed_code_block_stops_the_release(tmp_path: Path, version: str) -> None:
    path = _changelog(tmp_path, "## [0.3.0]\n- 新\n```bash\nuv run x\n## [0.2.0]\n- 旧\n")
    with pytest.raises(SystemExit, match="CHANGELOG.md 第 3 行的代码块没有关上"):
        feed_script.extract_release_notes(version, path)


def test_an_empty_section_or_a_missing_changelog_stops_the_release(tmp_path: Path) -> None:
    path = _changelog(tmp_path, "## [1.0.0] - 2026-12-19\n\n  \n## [0.9.0]\n- old\n")
    with pytest.raises(SystemExit, match="1.0.0"):
        feed_script.extract_release_notes("1.0.0", path)
    with pytest.raises(SystemExit, match="CHANGELOG.md"):
        feed_script.extract_release_notes("1.0.0", tmp_path / "missing" / "CHANGELOG.md")


def test_main_puts_the_notes_in_every_feed_and_the_notes_file(tmp_path: Path) -> None:
    pkgs = tmp_path / "pkgs"
    out = tmp_path / "out"
    pkgs.mkdir()
    _installer(pkgs, "xuntu_0.2.0-beta.4_win_x64-setup.exe")
    notes_file = tmp_path / "release-notes.md"
    expected = "### 新增\n- **在线更新**：检查新版本。\n- 下载安装。"

    feed_script.main(
        [
            "0.2.0-beta.4",
            str(pkgs),
            "--output-dir",
            str(out),
            "--changelog",
            str(_changelog(tmp_path)),
            "--notes-output",
            str(notes_file),
            "--skip-remote-check",
        ]
    )

    for name in ("latest.yml", "latest-linux.yml", "latest-mac.yml"):
        raw = (out / name).read_bytes()
        assert b"\r" not in raw
        assert "在线更新".encode() in raw, "UTF-8 text, not \\u escapes"
        assert json.loads(raw.decode("utf-8"))["releaseNotes"] == expected
    assert notes_file.read_bytes() == (expected + "\n").encode("utf-8")
    assert not (out / "release-notes.md").exists()


def test_main_writes_the_notes_file_before_any_feed(tmp_path: Path) -> None:
    pkgs = tmp_path / "pkgs"
    pkgs.mkdir()
    _installer(pkgs, "xuntu_0.2.0-beta.4_win_x64-setup.exe")
    notes_file = tmp_path / "not-yet" / "release-notes.md"
    args = ["0.2.0-beta.4", str(pkgs), "--changelog", str(_changelog(tmp_path))]

    feed_script.main(
        [
            *args,
            "--output-dir",
            str(tmp_path / "out"),
            "--notes-output",
            str(notes_file),
            "--skip-remote-check",
        ]
    )
    assert notes_file.read_text(encoding="utf-8").startswith("### 新增")

    blocked = tmp_path / "a-file"
    blocked.write_text("", encoding="utf-8")
    with pytest.raises(OSError):
        feed_script.main(
            [
                *args,
                "--output-dir",
                str(tmp_path / "out2"),
                "--notes-output",
                str(blocked / "notes.md"),
                "--skip-remote-check",
            ]
        )
    assert not (tmp_path / "out2").exists(), "no feed goes out when its notes could not be written"


def test_main_refuses_a_version_missing_from_the_changelog(tmp_path: Path) -> None:
    pkgs = tmp_path / "pkgs"
    pkgs.mkdir()
    _installer(pkgs, "xuntu_9.9.9_win_x64-setup.exe")
    with pytest.raises(SystemExit, match="9.9.9"):
        feed_script.main(
            [
                "9.9.9",
                str(pkgs),
                "--output-dir",
                str(tmp_path / "out"),
                "--changelog",
                str(_changelog(tmp_path)),
                "--skip-remote-check",
            ]
        )
    assert not (tmp_path / "out").exists(), "nothing is written for a release without notes"


def test_the_release_workflow_takes_its_notes_from_the_changelog() -> None:
    workflows = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    release = (workflows / "desktop-release.yml").read_text(encoding="utf-8")
    assert "--generate-notes" not in release
    assert "--notes-output ../release-notes.md" in release, "outside the uploaded ./*"
    assert 'gh release create "${TAG_NAME}" ./*' in release
    assert 'gh release edit "${TAG_NAME}" --notes-file ../release-notes.md' in release
    assert release.count("--notes-file ../release-notes.md") == 2, "new and existing releases"
    build = release.split("\n  release:")[0]
    assert "f.extract_release_notes(" in build, "a missing section fails before building"
    feed = (workflows / "publish-update-feed.yml").read_text(encoding="utf-8")
    assert "scripts/publish_update_feed.py" in feed and "--changelog" not in feed, (
        "uses the default"
    )
