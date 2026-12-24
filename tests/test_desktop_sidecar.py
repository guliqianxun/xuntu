"""Integration tests for the controlled desktop sidecar lifecycle."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from process_tree import running

from xuntu import desktop_sidecar, main


def test_desktop_sidecar_handshake_and_stdin_graceful_shutdown(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    library_dir = tmp_path / "library"
    web_dist = tmp_path / "web_dist"
    web_dist.mkdir()
    (web_dist / "index.html").write_text(
        "<!doctype html><title>xuntu desktop</title>", encoding="utf-8"
    )

    with running(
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
    ) as proc:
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

    with running(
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
    ) as proc:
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


class _Site(BaseHTTPRequestHandler):
    """Stands in for the web: the sidecar's fetches come here through HTTP_PROXY."""

    def do_GET(self) -> None:
        body = (
            "<!doctype html><html><head><title>Sea fog at night</title></head><body><article>"
            "<h1>Sea fog at night</h1><p>Warm air over cold water makes fog that lasts.</p>"
            "</article></body></html>"
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        pass


def test_a_web_page_can_be_imported_while_the_shell_holds_stdin(tmp_path: Path) -> None:
    """#99: on Windows a child that inherits the watched stdin pipe hangs as it starts, so the
    process that fetches the page must not be given it."""
    # Read by the sidecar and by the process it starts: a public address for a made-up name.
    (tmp_path / "sitecustomize.py").write_text(
        "import socket\n"
        "real = socket.getaddrinfo\n"
        "def fake(host, port, *args, **kwargs):\n"
        "    host = '93.184.216.34' if host == 'fog.example.org' else host\n"
        "    return real(host, port, *args, **kwargs)\n"
        "socket.getaddrinfo = fake\n",
        encoding="utf-8",
    )
    site = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    env = {k: v for k, v in os.environ.items() if not k.upper().endswith("_PROXY")}
    env["HTTP_PROXY"] = f"http://127.0.0.1:{site.server_address[1]}"
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(tmp_path), env.get("PYTHONPATH")]))
    env["XUNTU_DISABLE_RSS_SCHEDULER"] = "1"
    try:
        with running(
            [
                sys.executable,
                "-m",
                "xuntu.desktop_sidecar",
                "--port",
                "0",
                "--data-dir",
                str(tmp_path / "data"),
                "--library-dir",
                str(tmp_path / "library"),
                "--watch-stdin",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        ) as proc:
            assert proc.stdout is not None
            ready_line = proc.stdout.readline().strip()
            assert ready_line.startswith("XUNTU_READY "), ready_line
            base_url = ready_line.split(" ", 1)[1]
            with httpx.Client(base_url=base_url, timeout=10.0, trust_env=False) as client:
                job = client.post(
                    "/api/web/import-url", json={"url": "http://fog.example.org/post"}
                ).json()
                deadline = time.monotonic() + 30
                while job["status"] not in {"completed", "failed"} and time.monotonic() < deadline:
                    time.sleep(0.1)
                    job = client.get(f"/api/web/import-jobs/{job['job_id']}").json()
                assert (job["status"], job["title"]) == ("completed", "Sea fog at night"), job
            assert proc.stdin is not None
            proc.stdin.close()
            assert proc.wait(timeout=10) == 0
    finally:
        site.shutdown()
        site.server_close()
