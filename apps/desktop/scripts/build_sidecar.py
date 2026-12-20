"""Build the frontend static bundle and freeze the Python FastAPI sidecar with PyInstaller."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import urllib.request
from collections.abc import Mapping
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
WEB_DIR = REPO_ROOT / "apps" / "web"
DESKTOP_DIR = REPO_ROOT / "apps" / "desktop"
ICONS_OUT = DESKTOP_DIR / "build" / "icons"
SIDECAR_OUT = DESKTOP_DIR / "sidecar"
PYINSTALLER_WORK = DESKTOP_DIR / ".pyinstaller"

COPY_METADATA = [
    "genai-prices",
    "pydantic-ai-slim",
    "pydantic",
    "pydantic-core",
    "openai",
    "google-genai",
    "pypdfium2",
    "pypdf",
    "fastapi",
    "uvicorn",
    "xuntu",
    "httpx",
    "httpx2",
    "starlette",
]

HIDDEN_IMPORTS = [
    "xuntu.main",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
]


def run_step(cmd: list[str], *, cwd: Path, env: Mapping[str, str] | None = None) -> None:
    print(f"==> Running: {' '.join(cmd)} (cwd={cwd})", flush=True)
    subprocess.run(cmd, cwd=cwd, check=True, env=env)


def reproducible_env(env: Mapping[str, str]) -> dict[str, str]:
    """Same sources, same bytes, so an update can reuse the blocks of files that did not change.

    A given SOURCE_DATE_EPOCH wins; otherwise the last commit time (none in the Docker build).
    """
    out = {**env, "PYTHONHASHSEED": "0"}
    if not out.get("SOURCE_DATE_EPOCH"):
        try:
            stamp = subprocess.run(
                ["git", "log", "-1", "--format=%ct"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            ).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            stamp = ""
        if stamp:
            out["SOURCE_DATE_EPOCH"] = stamp
        else:
            out.pop("SOURCE_DATE_EPOCH", None)
    return out


def smoke_test_sidecar(exe_path: Path) -> None:
    print(f"==> Smoke-testing frozen sidecar: {exe_path}", flush=True)
    with tempfile.TemporaryDirectory(prefix="xuntu-sidecar-smoke-") as tmp:
        tmp_root = Path(tmp)
        proc = subprocess.Popen(
            [
                str(exe_path),
                "--port",
                "0",
                "--data-dir",
                str(tmp_root / "data"),
                "--library-dir",
                str(tmp_root / "library"),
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
            if not ready_line.startswith("XUNTU_READY http://127.0.0.1:"):
                stderr_out = proc.stderr.read() if proc.stderr else ""
                raise RuntimeError(f"Unexpected sidecar handshake: {ready_line!r}\n{stderr_out}")
            base_url = ready_line.split(" ", 1)[1]

            with urllib.request.urlopen(f"{base_url}/api/health", timeout=8) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                assert payload["status"] == "ok", payload

            with urllib.request.urlopen(f"{base_url}/", timeout=8) as resp:
                html = resp.read().decode("utf-8")
                assert '<div id="root"></div>' in html, "Bundled web index.html missing root mount"

            with urllib.request.urlopen(f"{base_url}/api/format-plugins", timeout=8) as resp:
                plugins = json.loads(resp.read().decode("utf-8"))
                assert isinstance(plugins.get("plugins"), list) and len(plugins["plugins"]) >= 5, (
                    plugins
                )

            assert proc.stdin is not None
            proc.stdin.close()
            code = proc.wait(timeout=10)
            if code != 0:
                raise RuntimeError(f"Sidecar exited with non-zero code {code}")
            print("==> Frozen sidecar smoke test passed!", flush=True)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def main() -> None:
    from generate_icon import generate_icons

    generate_icons(ICONS_OUT)

    npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
    web_dist = WEB_DIR / "dist"
    if os.getenv("XUNTU_SKIP_WEB_BUILD") != "1" or not (web_dist / "index.html").is_file():
        run_step([npm_cmd, "run", "build"], cwd=WEB_DIR)

    if SIDECAR_OUT.exists():
        shutil.rmtree(SIDECAR_OUT)
    PYINSTALLER_WORK.mkdir(parents=True, exist_ok=True)

    sep = ";" if os.name == "nt" else ":"
    pyinstaller_cmd = [
        "uv",
        "run",
        "--frozen",
        "--with",
        "pyinstaller>=6.10,<7",
        "python",
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--name",
        "xuntu-sidecar",
        "--distpath",
        str(PYINSTALLER_WORK / "dist"),
        "--workpath",
        str(PYINSTALLER_WORK / "build"),
        "--specpath",
        str(PYINSTALLER_WORK),
        "--paths",
        str(REPO_ROOT / "src"),
        "--add-data",
        f"{web_dist}{sep}web_dist",
        "--add-data",
        f"{REPO_ROOT / 'src' / 'xuntu' / 'locales'}{sep}xuntu/locales",
        "--collect-all",
        "pypdfium2",
        "--collect-all",
        "pypdfium2_raw",
        "--collect-data",
        "genai_prices",
        "--collect-submodules",
        "xuntu",
        "--collect-submodules",
        "pydantic_ai",
    ]
    # Official installers bundle the closed `xuntu_pro` package when it is installed in the
    # build environment; it is loaded dynamically, so PyInstaller cannot discover it itself.
    if importlib.util.find_spec("xuntu_pro") is not None:
        print("==> Bundling xuntu_pro (commercial build)", flush=True)
        pyinstaller_cmd.extend(["--collect-all", "xuntu_pro"])
    else:
        print("==> xuntu_pro not installed: building without it", flush=True)
    for pkg in COPY_METADATA:
        pyinstaller_cmd.extend(["--copy-metadata", pkg])
    for mod in HIDDEN_IMPORTS:
        pyinstaller_cmd.extend(["--hidden-import", mod])
    pyinstaller_cmd.append(str(REPO_ROOT / "src" / "xuntu" / "desktop_sidecar.py"))

    env = reproducible_env(os.environ)
    print(f"==> SOURCE_DATE_EPOCH={env.get('SOURCE_DATE_EPOCH', '(unset)')}", flush=True)
    run_step(pyinstaller_cmd, cwd=REPO_ROOT, env=env)

    built_dir = PYINSTALLER_WORK / "dist" / "xuntu-sidecar"
    shutil.move(str(built_dir), str(SIDECAR_OUT))

    exe_name = "xuntu-sidecar.exe" if os.name == "nt" else "xuntu-sidecar"
    smoke_test_sidecar(SIDECAR_OUT / exe_name)


if __name__ == "__main__":
    main()
