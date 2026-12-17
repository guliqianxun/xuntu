from __future__ import annotations

import base64
import hashlib
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "publish_update_feed",
    Path(__file__).resolve().parents[1] / "scripts" / "publish_update_feed.py",
)
assert SPEC and SPEC.loader
feed_script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(feed_script)


def test_feed_lists_only_this_versions_packages(tmp_path: Path) -> None:
    setup = tmp_path / "xuntu_1.2.0-beta.1_win_x64-setup.exe"
    setup.write_bytes(b"installer")
    (tmp_path / "SHA256SUMS.txt").write_text("x", encoding="utf-8")

    feed = feed_script.build_feed("1.2.0-beta.1", tmp_path)

    assert feed["files"] == [
        {
            "url": "download/v1.2.0-beta.1/xuntu_1.2.0-beta.1_win_x64-setup.exe",
            "sha512": base64.b64encode(hashlib.sha512(b"installer").digest()).decode(),
            "size": 9,
        }
    ]

    (tmp_path / "xuntu_1.1.0_amd64.deb").write_bytes(b"old")
    with pytest.raises(SystemExit, match="1.1.0"):
        feed_script.build_feed("1.2.0-beta.1", tmp_path)


def test_feed_refuses_to_go_out_without_the_windows_installer(tmp_path: Path) -> None:
    (tmp_path / "xuntu_1.2.0_amd64.deb").write_bytes(b"deb")
    with pytest.raises(SystemExit, match="Windows"):
        feed_script.build_feed("1.2.0", tmp_path)


def test_feed_checks_the_published_file_is_the_same_size(monkeypatch: pytest.MonkeyPatch) -> None:
    class Response:
        headers = {"Content-Length": "8"}

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_: object) -> None: ...

    monkeypatch.setattr(feed_script.urllib.request, "urlopen", lambda *_a, **_k: Response())
    with pytest.raises(SystemExit, match="不是同一个文件"):
        feed_script.check_downloads({"files": [{"url": "download/v1.0.0/a.exe", "size": 9}]})


def test_main_writes_all_platform_feeds_to_custom_output_dir(tmp_path: Path) -> None:
    pkgs = tmp_path / "pkgs"
    out = tmp_path / "out"
    pkgs.mkdir()
    (pkgs / "xuntu_1.2.0-beta.1_win_x64-setup.exe").write_bytes(b"win-bin")
    (pkgs / "xuntu_1.2.0-beta.1_amd64.deb").write_bytes(b"deb-bin")

    feed_script.main(["1.2.0-beta.1", str(pkgs), "--output-dir", str(out), "--skip-remote-check"])

    for name in ("latest.yml", "latest-linux.yml", "latest-mac.yml"):
        path = out / name
        assert path.exists()
        assert "1.2.0-beta.1" in path.read_text(encoding="utf-8")
