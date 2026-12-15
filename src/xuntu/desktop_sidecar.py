"""Controlled local FastAPI sidecar entrypoint for the Electron desktop shell."""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import socket
import sys
import threading
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import uvicorn

PREFERRED_PORTS = tuple(range(18010, 18021))


def default_user_base_dir() -> Path:
    if sys.platform == "win32":
        base = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "xuntu"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "xuntu"
    xdg = os.getenv("XDG_DATA_HOME")
    return (Path(xdg) if xdg else Path.home() / ".local" / "share") / "xuntu"


def default_web_dist_dir() -> Path:
    if getattr(sys, "frozen", False):
        meipass = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        for candidate in (
            meipass / "web_dist",
            Path(sys.executable).resolve().parent / "web_dist",
            Path(sys.executable).resolve().parent / "_internal" / "web_dist",
        ):
            if candidate.is_dir():
                return candidate
        return meipass / "web_dist"
    return Path(__file__).resolve().parents[2] / "apps" / "web" / "dist"


def bind_loopback_socket(host: str, requested_port: int | None) -> tuple[socket.socket, int]:
    candidates = [requested_port] if requested_port is not None else [*PREFERRED_PORTS, 0]
    last_error: OSError | None = None
    for port in candidates:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind((host, port))
            sock.setblocking(False)
            return sock, int(sock.getsockname()[1])
        except OSError as error:
            last_error = error
            sock.close()
    raise RuntimeError(f"无法绑定本地回环端口: {last_error}")


def configure_logging(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


class HandshakeServer(uvicorn.Server):
    """Emits XUNTU_READY only after FastAPI lifespan and socket startup succeed."""

    def __init__(self, config: uvicorn.Config, ready_url: str, emit_line) -> None:
        super().__init__(config)
        self._ready_url = ready_url
        self._emit_line = emit_line

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        if self.started:
            self._emit_line(f"XUNTU_READY {self._ready_url}")


def start_stdin_watchdog(server: uvicorn.Server) -> None:
    def _watch() -> None:
        try:
            while True:
                chunk = sys.stdin.buffer.read(64)
                if not chunk:
                    break
        except Exception:
            pass
        server.should_exit = True

    watcher = threading.Thread(target=_watch, name="xuntu-stdin-watchdog", daemon=True)
    watcher.start()


def _constant_time_eq(left: str, right: str) -> bool:
    if not left or not right:
        return False
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


async def _send_json_response(send: Any, status: int, payload: dict[str, str]) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"cache-control", b"no-store"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def wrap_sidecar_session_auth(
    app: Any,
    *,
    bootstrap_token: str,
    session_secret: str,
) -> Any:
    """Protect the local sidecar behind a per-launch bootstrap token and HttpOnly session cookie."""

    async def _guarded_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await app(scope, receive, send)
            return

        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "")

        if path == "/__desktop_auth" and method == "GET":
            raw_qs = scope.get("query_string", b"")
            qs_text = (
                raw_qs.decode("latin-1") if isinstance(raw_qs, (bytes, bytearray)) else str(raw_qs)
            )
            params = parse_qs(qs_text, keep_blank_values=True)
            candidate = (params.get("token") or [""])[0]
            if _constant_time_eq(candidate, bootstrap_token):
                cookie_header = (
                    f"xuntu_sidecar_session={session_secret}; HttpOnly; SameSite=Strict; Path=/"
                ).encode("latin-1")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 303,
                        "headers": [
                            (b"location", b"/"),
                            (b"set-cookie", cookie_header),
                            (b"cache-control", b"no-store"),
                            (b"content-length", b"0"),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": b""})
                return
            await _send_json_response(send, 401, {"detail": "无效的桌面端会话引导令牌"})
            return

        authenticated = False
        for raw_name, raw_value in scope.get("headers") or ():
            header_name = raw_name.decode("latin-1").lower()
            if header_name == "x-xuntu-sidecar-token":
                if _constant_time_eq(raw_value.decode("latin-1").strip(), session_secret):
                    authenticated = True
                    break
            elif header_name == "cookie":
                jar = SimpleCookie()
                try:
                    jar.load(raw_value.decode("latin-1"))
                except CookieError:
                    continue
                morsel = jar.get("xuntu_sidecar_session")
                if morsel is not None and _constant_time_eq(morsel.value, session_secret):
                    authenticated = True
                    break

        if authenticated:
            await app(scope, receive, send)
            return

        if method == "GET" and path == "/api/health":
            await _send_json_response(send, 200, {"status": "ok"})
            return

        await _send_json_response(send, 401, {"detail": "未授权的本地桌面会话请求"})

    return _guarded_app


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run local xuntu desktop sidecar.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--library-dir", default=None)
    parser.add_argument("--web-dist", default=None)
    parser.add_argument("--watch-stdin", action="store_true")
    parser.add_argument("--require-session-token", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "--web-import-worker":
        from xuntu.parsing.web_import_worker import main as worker_main

        return worker_main(raw_argv[1:])

    os.environ.setdefault("PYTHONUTF8", "1")
    if hasattr(sys.stdout, "reconfigure") and sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
        except Exception:
            pass

    args = parse_args(raw_argv)
    base_dir = default_user_base_dir()
    data_dir = Path(args.data_dir or os.getenv("XUNTU_DATA") or (base_dir / "data")).resolve()
    library_dir = Path(
        args.library_dir or os.getenv("XUNTU_LIBRARY") or (base_dir / "library")
    ).resolve()
    web_dist = Path(
        args.web_dist or os.getenv("XUNTU_WEB_DIST") or default_web_dist_dir()
    ).resolve()

    data_dir.mkdir(parents=True, exist_ok=True)
    library_dir.mkdir(parents=True, exist_ok=True)
    log_path = data_dir / "desktop-sidecar.log"
    configure_logging(log_path)

    stdout_stream = sys.stdout

    def emit(line: str) -> None:
        logging.info(re.sub(r"token=[^&\s]+", "token=[REDACTED]", line))
        if stdout_stream is not None:
            try:
                stdout_stream.write(line + "\n")
                stdout_stream.flush()
            except Exception:
                pass

    os.environ["XUNTU_DATA"] = str(data_dir)
    os.environ["XUNTU_LIBRARY"] = str(library_dir)
    os.environ["XUNTU_WEB_DIST"] = str(web_dist)
    os.environ["XUNTU_BIND_HOST"] = args.host

    sock: socket.socket | None = None
    try:
        sock, actual_port = bind_loopback_socket(args.host, args.port)
        from xuntu.main import app

        asgi_app: Any = app
        ready_url = f"http://{args.host}:{actual_port}"
        if args.require_session_token:
            bootstrap_token = secrets.token_urlsafe(32)
            session_secret = secrets.token_urlsafe(32)
            asgi_app = wrap_sidecar_session_auth(
                app,
                bootstrap_token=bootstrap_token,
                session_secret=session_secret,
            )
            ready_url = f"{ready_url}/__desktop_auth?token={bootstrap_token}"
        config = uvicorn.Config(
            app=asgi_app,
            host=args.host,
            port=actual_port,
            log_config=None,
            access_log=False,
            lifespan="on",
        )
        server = HandshakeServer(config=config, ready_url=ready_url, emit_line=emit)
        if args.watch_stdin:
            start_stdin_watchdog(server)
        asyncio.run(server.serve(sockets=[sock]))
        return 0
    except BaseException as error:
        logging.exception("Sidecar failed to start or crashed")
        message = str(error).strip() or error.__class__.__name__
        emit(f"XUNTU_ERROR {message}（日志：{log_path}）")
        return 1
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
