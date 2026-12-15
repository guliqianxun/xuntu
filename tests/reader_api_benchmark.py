"""Measure cold process and warm API reads using only generated fixture data.

Usage: python tests/reader_api_benchmark.py <repository-root> [full|reader]
Requires the application's development dependencies in the executing interpreter.
"""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx


def measure(source: Path, view: str):
    results = []
    for trial in range(1, 4):
        with TemporaryDirectory(prefix="xuntu-reader-api-") as temporary:
            data = Path(temporary) / "data"
            env = {
                **os.environ,
                "PYTHONPATH": str(source / "src"),
                "XUNTU_DATA": str(data),
                "XUNTU_LIBRARY": str(Path(temporary) / "library"),
                "XUNTU_EXPERIMENTS_ROOT": str(Path(temporary) / "experiments"),
            }
            env.pop("XUNTU_ZOTERO_DB", None)
            fixture = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).with_name("reader_performance_fixture.py")),
                    str(data),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            ident = json.loads(fixture.stdout)["paper_id"]
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "xuntu.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--log-level",
                    "error",
                ],
                env=env,
                cwd=source,
            )
            try:
                with httpx.Client(
                    base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=60
                ) as client:
                    for _ in range(200):
                        try:
                            if client.get("/api/health").is_success:
                                break
                        except httpx.ConnectError:
                            pass
                        if process.poll() is not None:
                            raise RuntimeError("Fixture server exited before startup")
                        time.sleep(0.05)
                    else:
                        raise RuntimeError("Fixture server did not start")
                    base = f"/api/papers/{ident}"
                    for index in range(3):
                        start = time.perf_counter()
                        response = client.get(
                            base + "/knowledge" + ("?view=reader" if view == "reader" else "")
                        )
                        elapsed = (time.perf_counter() - start) * 1000
                        response.raise_for_status()
                        results.append(
                            {
                                "trial": trial,
                                "read": "cold" if index == 0 else "warm",
                                "ms": elapsed,
                                "bytes": len(response.content),
                            }
                        )
                    pdf = client.get(base + "/pdf")
                    cached = client.get(
                        base + "/pdf", headers={"If-None-Match": pdf.headers["etag"]}
                    )
                    results.append(
                        {
                            "trial": trial,
                            "read": "pdf-conditional",
                            "status": cached.status_code,
                            "bytes": len(cached.content),
                        }
                    )
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    measure(Path(sys.argv[1]).resolve(), sys.argv[2] if len(sys.argv) > 2 else "reader")
