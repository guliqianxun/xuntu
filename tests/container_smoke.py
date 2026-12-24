"""Check the packaged reader against an isolated, empty data directory."""

import asyncio
import gzip
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx


async def check():
    from xuntu.main import app, lifespan

    async with lifespan(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", trust_env=False
        ) as client:
            for path in ("/api/health", "/api/papers", "/"):
                response = await client.get(path)
                assert response.status_code == 200, (path, response.status_code)
            assert (await client.get("/api/health")).json()["paper_count"] == 0
            html = (await client.get("/")).text
            script = re.search(r'src="(/assets/[^\"]+\.js)"', html)
            assert script, "Packaged homepage must reference a built JavaScript entry"
            asset = script.group(1)
            identity = await client.get(asset, headers={"Accept-Encoding": "identity"})
            # This client is loopback (127.0.0.1): served as built, no gzip work (#50).
            loopback = await client.get(asset, headers={"Accept-Encoding": "gzip"})
            assert "content-encoding" not in loopback.headers
            assert loopback.content == identity.content
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("192.168.1.20", 50000)),
                base_url="http://test",
                trust_env=False,
            ) as lan:
                compressed = await lan.get(asset, headers={"Accept-Encoding": "gzip"})
                async with lan.stream("GET", asset, headers={"Accept-Encoding": "gzip"}) as stream:
                    raw = b"".join([chunk async for chunk in stream.aiter_raw()])
            assert identity.status_code == compressed.status_code == 200
            assert "content-encoding" not in identity.headers
            assert compressed.headers["content-encoding"] == "gzip"
            assert "accept-encoding" in compressed.headers["vary"].lower()
            assert identity.content == compressed.content
            assert len(raw) < len(identity.content)
            assert gzip.decompress(raw) == identity.content
            # Verify test hosts are rejected once test-host override is absent.
            os.environ.pop("XUNTU_ALLOW_TEST_HOSTS", None)
            try:
                rejected = await client.get("/api/health", headers={"Host": "test"})
                assert rejected.status_code == 400, rejected.status_code
            finally:
                os.environ["XUNTU_ALLOW_TEST_HOSTS"] = "1"
    print("Isolated reader startup and packaged HTTP routes passed")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="xuntu-container-smoke-") as temporary:
        root = Path(temporary)
        for name in ("data", "library"):
            (root / name).mkdir()
        os.environ.update(
            XUNTU_DATA=str(root / "data"),
            XUNTU_LIBRARY=str(root / "library"),
            XUNTU_ALLOW_TEST_HOSTS="1",
        )
        os.environ.pop("XUNTU_ZOTERO_DB", None)
        asyncio.run(check())
