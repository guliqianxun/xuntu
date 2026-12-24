"""Offline tests for pure-Python RFC 8032 Ed25519 and Xuntu desktop license API."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xuntu import main
from xuntu.core import ed25519
from xuntu.core import license as license_module
from xuntu.core.license import (
    LICENSE_FILENAME,
    LicenseError,
    LicenseStore,
    b64url_encode,
    configured_public_keys,
    issue_license_key,
    load_pro_plugin,
    verify_license_key,
)


def test_ed25519_matches_rfc8032_section_7_1_vectors() -> None:
    """Verify bit-for-bit compatibility with official RFC 8032 test vectors 1, 2, and 3."""
    vectors = [
        # Test 1: empty message
        (
            "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
            "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
            b"",
            (
                "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
            ),
        ),
        # Test 2: 1-byte message 0x72
        (
            "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
            "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
            bytes.fromhex("72"),
            (
                "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
                "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
            ),
        ),
        # Test 3: 2-byte message 0xaf82
        (
            "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
            "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
            bytes.fromhex("af82"),
            (
                "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
                "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"
            ),
        ),
    ]
    for seed_hex, expected_pub_hex, message, expected_sig_hex in vectors:
        seed = bytes.fromhex(seed_hex)
        expected_pub = bytes.fromhex(expected_pub_hex)
        expected_sig = bytes.fromhex(expected_sig_hex)

        pub = ed25519.public_key_from_seed(seed)
        assert pub == expected_pub
        sig = ed25519.sign(seed, message)
        assert sig == expected_sig
        assert ed25519.verify(pub, message, sig) is True
        # Flipping 1 bit in signature or message must fail verification.
        bad_sig = bytearray(sig)
        bad_sig[0] ^= 0x01
        assert ed25519.verify(pub, message, bytes(bad_sig)) is False
        assert ed25519.verify(pub, message + b"!", sig) is False


def test_offline_license_issue_verify_tamper_and_expiry() -> None:
    seed, pub = ed25519.generate_keypair()
    other_seed, other_pub = ed25519.generate_keypair()
    assert other_seed != seed
    now = 1_765_000_000

    key = issue_license_key(
        private_seed=seed,
        plan="pro_lifetime",
        holder_name="林同学",
        holder_email="lin@example.com",
        issued_at=now,
    )
    assert key.startswith("XUNTU1.")

    verified = verify_license_key(key, public_keys={"k1": pub}, now=now + 100)
    assert verified["status"] == "active"
    assert verified["is_pro"] is True
    assert verified["plan"] == "pro_lifetime"
    assert verified["holder_name"] == "林同学"
    assert "pro" in verified["features"]

    # Wrong public key must fail.
    with pytest.raises(LicenseError, match="签名校验失败"):
        verify_license_key(key, public_keys={"k1": other_pub}, now=now + 100)

    # Tampering payload must fail.
    parts = key.split(".")
    tampered_payload = parts[1][:-1] + ("A" if parts[1][-1] != "A" else "B")
    with pytest.raises(LicenseError):
        verify_license_key(f"{parts[0]}.{tampered_payload}.{parts[2]}", public_keys={"k1": pub})

    # Expired annual license reports expired + is_pro=False.
    annual = issue_license_key(
        private_seed=seed,
        plan="pro_annual",
        holder_name="年度用户",
        issued_at=now,
        expires_at=now + 3600,
    )
    expired = verify_license_key(annual, public_keys={"k1": pub}, now=now + 7200)
    assert expired["status"] == "expired"
    assert expired["is_pro"] is False
    assert expired["features"] == []


def test_license_api_lifecycle_and_corruption_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(main, "DATA", data)
    monkeypatch.setattr(main, "LIBRARY", library)
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)

    seed, pub = ed25519.generate_keypair()
    monkeypatch.setattr(license_module, "EMBEDDED_PUBLIC_KEYS", {"k1": b64url_encode(pub)})

    good_key = issue_license_key(
        private_seed=seed,
        plan="supporter",
        holder_name="Early Bird",
        holder_email="bird@example.com",
    )
    expired_key = issue_license_key(
        private_seed=seed,
        plan="pro_annual",
        holder_name="Expired",
        issued_at=int(time.time()) - 7200,
        expires_at=int(time.time()) - 3600,
    )

    with TestClient(main.app) as client:
        # 1) Default community state.
        res0 = client.get("/api/license")
        assert res0.status_code == 200
        assert res0.json()["status"] == "community"
        assert res0.json()["is_pro"] is False
        assert res0.json()["issuer_configured"] is True

        # 2) Expired key rejected cleanly with 422.
        res_exp = client.post("/api/license/activate", json={"license_key": expired_key})
        assert res_exp.status_code == 422

        # 3) Valid offline key activates and persists to data/.license.json.
        res_ok = client.post("/api/license/activate", json={"license_key": good_key})
        assert res_ok.status_code == 200, res_ok.text
        body = res_ok.json()
        assert body["status"] == "active"
        assert body["is_pro"] is True
        assert body["plan"] == "supporter"
        assert (data / LICENSE_FILENAME).is_file()

        # 4) Subsequent GET returns active Pro status.
        res_get = client.get("/api/license")
        assert res_get.status_code == 200
        assert res_get.json()["is_pro"] is True
        assert res_get.json()["holder_name"] == "Early Bird"

        # 5) DELETE removes local activation.
        res_del = client.delete("/api/license")
        assert res_del.status_code == 200
        assert res_del.json()["status"] == "community"
        assert not (data / LICENSE_FILENAME).exists()

        # 6) Corrupted local license file fails closed without crashing.
        (data / LICENSE_FILENAME).write_text("{not-json", encoding="utf-8")
        res_bad = client.get("/api/license")
        assert res_bad.status_code == 200
        assert res_bad.json()["status"] == "invalid"
        assert res_bad.json()["is_pro"] is False


def test_license_cli_roundtrip(tmp_path: Path) -> None:
    # Worst-case console: a piped stdout that cannot encode the CLI's Chinese notices.
    ascii_stdio = {**os.environ, "PYTHONIOENCODING": "ascii"}
    seed_file = tmp_path / "k1.ed25519.key"
    gen = subprocess.run(
        [
            sys.executable,
            "scripts/xuntu_license_cli.py",
            "keygen",
            "--out-private-file",
            str(seed_file),
        ],
        capture_output=True,
        encoding="ascii",
        env=ascii_stdio,
        check=True,
    )
    assert seed_file.is_file()
    pub_line = [
        line.strip()
        for line in gen.stdout.splitlines()
        if line.strip() and not line.startswith("[") and not line.startswith("PUBLIC")
    ]
    # Extract the embedded dict line to recover public key cleanly.
    embed_line = next(line for line in gen.stdout.splitlines() if "EMBEDDED_PUBLIC_KEYS =" in line)
    pub_b64 = json.loads(embed_line.split("=", 1)[1].strip())["k1"]
    assert pub_b64 in pub_line

    issued = subprocess.run(
        [
            sys.executable,
            "scripts/xuntu_license_cli.py",
            "issue",
            "--private-key-file",
            str(seed_file),
            "--plan",
            "pro_lifetime",
            "--name",
            "CLI Buyer",
            "--email",
            "buyer@example.com",
        ],
        capture_output=True,
        encoding="ascii",
        env=ascii_stdio,
        check=True,
    )
    license_key = issued.stdout.strip()
    assert license_key.startswith("XUNTU1.")

    verified = subprocess.run(
        [
            sys.executable,
            "scripts/xuntu_license_cli.py",
            "verify",
            f"--public-key={pub_b64}",
            "--key",
            license_key,
        ],
        capture_output=True,
        encoding="ascii",
        env=ascii_stdio,
        check=True,
    )
    payload = json.loads(verified.stdout)
    assert payload["is_pro"] is True
    assert payload["holder_name"] == "CLI Buyer"

    store = LicenseStore(data_root=lambda: tmp_path / "app", public_keys_override={"k1": pub_b64})
    activated = store.activate(license_key)
    assert activated["is_pro"] is True


def test_license_cli_accepts_keys_starting_with_dash() -> None:
    # base64url keys start with "-" about 1 in 64 times; this fixed pair has both.
    seed_b64 = "-Yvc5Y8-va8INuaAsyCyfeDGnenAkYQlQ3bo1TKt77g"
    pub_b64 = "-LwZIcjchDYGVf48wUUqFB2Xu1qTmD7GaCmVKP5S78c"
    cli = [sys.executable, "scripts/xuntu_license_cli.py"]
    # Same ascii pipe as the roundtrip test: the CLI backslash-escapes Chinese into valid JSON.
    ascii_stdio = {**os.environ, "PYTHONIOENCODING": "ascii"}
    run = {"capture_output": True, "encoding": "ascii", "env": ascii_stdio, "check": True}

    issued = subprocess.run([*cli, "issue", f"--private-key={seed_b64}", "--name", "Dash"], **run)
    verified = subprocess.run(
        [*cli, "verify", f"--public-key={pub_b64}", "--key", issued.stdout.strip()], **run
    )
    assert json.loads(verified.stdout)["holder_name"] == "Dash"


def test_env_public_keys_are_ignored_once_a_release_key_is_embedded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _release_seed, release_pub = ed25519.generate_keypair()
    attacker_seed, attacker_pub = ed25519.generate_keypair()
    monkeypatch.setattr(license_module, "EMBEDDED_PUBLIC_KEYS", {"k1": b64url_encode(release_pub)})
    monkeypatch.setenv("XUNTU_LICENSE_PUBLIC_KEY", b64url_encode(attacker_pub))
    monkeypatch.setenv("XUNTU_LICENSE_PUBLIC_KEYS", json.dumps({"k2": b64url_encode(attacker_pub)}))

    assert configured_public_keys() == {"k1": release_pub}
    for kid in ("k1", "k2"):
        forged = issue_license_key(private_seed=attacker_seed, key_id=kid)
        with pytest.raises(LicenseError):
            verify_license_key(forged)


# Doubles as the reference skeleton for the separately distributed private package.
FAKE_PRO_PACKAGE = """
from fastapi import APIRouter, Depends

from xuntu.core.license import require_feature
from xuntu.library.rss_feeds import ensure_rss_schema  # packages already out look for it here


def register(app, license_store):
    router = APIRouter(
        prefix="/api/pro", dependencies=[Depends(require_feature(license_store))]
    )

    @router.get("/ping")
    def ping():
        return {"ok": True}

    app.include_router(router)
"""


def test_pro_plugin_is_mounted_and_gated_by_license(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed, pub = ed25519.generate_keypair()
    store = LicenseStore(
        data_root=lambda: tmp_path / "data", public_keys_override={"k1": b64url_encode(pub)}
    )
    site = tmp_path / "site"
    (site / "xuntu_pro").mkdir(parents=True)
    (site / "xuntu_pro" / "__init__.py").write_text(FAKE_PRO_PACKAGE, encoding="utf-8")
    monkeypatch.delitem(sys.modules, "xuntu_pro", raising=False)
    monkeypatch.syspath_prepend(str(site))

    app = FastAPI()
    try:
        assert load_pro_plugin(app, store) is True
        client = TestClient(app)
        assert client.get("/api/pro/ping").status_code == 402

        store.activate(issue_license_key(private_seed=seed, plan="supporter"))
        assert client.get("/api/pro/ping").json() == {"ok": True}

        store.deactivate()
        assert client.get("/api/pro/ping").status_code == 402
    finally:
        sys.modules.pop("xuntu_pro", None)
