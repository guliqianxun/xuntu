"""Integration tests for the controlled desktop sidecar lifecycle."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from xuntu import desktop_sidecar, main


def test_desktop_sidecar_handshake_and_stdin_graceful_shutdown(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    library_dir = tmp_path / "library"
    web_dist = tmp_path / "web_dist"
    web_dist.mkdir()
    (web_dist / "index.html").write_text(
        "<!doctype html><title>xuntu desktop</title>", encoding="utf-8"
    )

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "xuntu.desktop_sidecar",
            "--port",
            "0",
            "--data-dir",
            str(data_dir),
            "--library-dir",
            str(library_dir),
            "--web-dist",
            str(web_dist),
            "--watch-stdin",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        assert proc.stdout is not None
        ready_line = proc.stdout.readline().strip()
        assert ready_line.startswith("XUNTU_READY http://127.0.0.1:"), ready_line
        base_url = ready_line.split(" ", 1)[1]

        with httpx.Client(timeout=5.0, trust_env=False) as client:
            health = client.get(f"{base_url}/api/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

            info = client.get(f"{base_url}/api/app-info")
            assert info.status_code == 200
            assert Path(info.json()["paths"]["data"]) == data_dir.resolve()

            home = client.get(f"{base_url}/")
            assert home.status_code == 200
            assert "xuntu desktop" in home.text

        # Closing stdin triggers clean FastAPI lifespan shutdown and releases data lock
        assert proc.stdin is not None
        proc.stdin.close()
        exit_code = proc.wait(timeout=10)
        assert exit_code == 0
        assert (data_dir / "desktop-sidecar.log").is_file()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_wrap_sidecar_session_auth_enforces_token_and_cookie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    library_dir = tmp_path / "library"
    library_dir.mkdir()
    monkeypatch.setattr(main, "DATA", data_dir)
    monkeypatch.setattr(main, "LIBRARY", library_dir)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    bootstrap_token = "boot-token-secret-xyz"
    session_secret = "session-secret-abc"
    guarded_app = desktop_sidecar.wrap_sidecar_session_auth(
        main.app,
        bootstrap_token=bootstrap_token,
        session_secret=session_secret,
    )

    with TestClient(guarded_app, follow_redirects=False) as client:
        # Unauthenticated endpoints are blocked except minimal /api/health.
        unauth_papers = client.get("/api/papers")
        assert unauth_papers.status_code == 401
        assert unauth_papers.json()["detail"] == "未授权的本地桌面会话请求"

        unauth_root = client.get("/")
        assert unauth_root.status_code == 401

        unauth_health = client.get("/api/health")
        assert unauth_health.status_code == 200
        assert unauth_health.json() == {"status": "ok"}

        # Wrong or missing bootstrap token returns 401.
        assert client.get("/__desktop_auth").status_code == 401
        bad_auth = client.get("/__desktop_auth?token=wrong-token")
        assert bad_auth.status_code == 401
        assert bad_auth.json()["detail"] == "无效的桌面端会话引导令牌"

        # Valid header token grants direct API access without cookie.
        assert (
            client.get("/api/papers", headers={"X-Xuntu-Sidecar-Token": "wrong"}).status_code == 401
        )
        hdr_papers = client.get("/api/papers", headers={"X-Xuntu-Sidecar-Token": session_secret})
        assert hdr_papers.status_code == 200
        assert hdr_papers.json() == []

        # Valid bootstrap token sets HttpOnly SameSite=Strict cookie and redirects to /.
        boot_res = client.get(f"/__desktop_auth?token={bootstrap_token}")
        assert boot_res.status_code == 303
        assert boot_res.headers["location"] == "/"
        set_cookie = boot_res.headers["set-cookie"]
        assert f"xuntu_sidecar_session={session_secret}" in set_cookie
        assert "HttpOnly" in set_cookie
        assert "SameSite=Strict" in set_cookie
        assert "Path=/" in set_cookie

        # Subsequent requests carry the session cookie and reach the full FastAPI app.
        cookie_papers = client.get("/api/papers")
        assert cookie_papers.status_code == 200
        assert cookie_papers.json() == []

        auth_health = client.get("/api/health")
        assert auth_health.status_code == 200
        assert "paper_count" in auth_health.json()


def test_desktop_sidecar_require_session_token_subprocess(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    library_dir = tmp_path / "library"
    web_dist = tmp_path / "web_dist"
    web_dist.mkdir()
    (web_dist / "index.html").write_text(
        "<!doctype html><title>xuntu secured</title>", encoding="utf-8"
    )

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "xuntu.desktop_sidecar",
            "--port",
            "0",
            "--data-dir",
            str(data_dir),
            "--library-dir",
            str(library_dir),
            "--web-dist",
            str(web_dist),
            "--watch-stdin",
            "--require-session-token",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        assert proc.stdout is not None
        ready_line = proc.stdout.readline().strip()
        assert ready_line.startswith("XUNTU_READY http://127.0.0.1:"), ready_line
        ready_url = ready_line.split(" ", 1)[1]
        assert "/__desktop_auth?token=" in ready_url
        base_url, token = ready_url.split("/__desktop_auth?token=", 1)

        with httpx.Client(timeout=5.0, trust_env=False, follow_redirects=False) as client:
            health = client.get(f"{base_url}/api/health")
            assert health.status_code == 200
            assert health.json() == {"status": "ok"}

            assert client.get(f"{base_url}/api/app-info").status_code == 401
            assert client.get(f"{base_url}/").status_code == 401
            assert client.get(f"{base_url}/__desktop_auth?token=invalid").status_code == 401

            boot = client.get(ready_url)
            assert boot.status_code == 303
            assert boot.headers["location"] == "/"

            info = client.get(f"{base_url}/api/app-info")
            assert info.status_code == 200
            assert Path(info.json()["paths"]["data"]) == data_dir.resolve()

            home = client.get(f"{base_url}/")
            assert home.status_code == 200
            assert "xuntu secured" in home.text

        assert proc.stdin is not None
        proc.stdin.close()
        exit_code = proc.wait(timeout=10)
        assert exit_code == 0
        log_text = (data_dir / "desktop-sidecar.log").read_text(encoding="utf-8")
        assert token not in log_text
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
