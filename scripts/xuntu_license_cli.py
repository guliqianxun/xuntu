"""Standalone offline Ed25519 license keygen, issuer, and verifier CLI for Xuntu.

Examples:
  # 1. Generate a keypair once (keep private seed strictly offline, NEVER commit it!)
  uv run --frozen python scripts/xuntu_license_cli.py keygen

  # 2. Issue a lifetime Pro license key for a buyer
  uv run --frozen python scripts/xuntu_license_cli.py issue \\
      --private-key-file ~/.xuntu-keys/k1.ed25519.key \\
      --plan pro_lifetime --name "林同学" --email "lin@example.com"

  # 3. Verify an issued license key offline
  uv run --frozen python scripts/xuntu_license_cli.py verify \\
      --public-key="<base64url-pubkey>" --key "XUNTU1...."

Base64url keys can start with "-", so always pass them as --public-key=<value> /
--private-key=<value>; with a space argparse reads such a key as another option.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
from pathlib import Path

from xuntu.core import ed25519
from xuntu.core.license import (
    DEFAULT_PLAN_FEATURES,
    LicenseError,
    b64url_encode,
    decode_key_bytes,
    issue_license_key,
    verify_license_key,
)


def _read_private_seed(args: argparse.Namespace) -> bytes:
    raw = ""
    if args.private_key_file:
        raw = Path(args.private_key_file).expanduser().read_text(encoding="utf-8").strip()
    elif args.private_key:
        raw = args.private_key.strip()
    else:
        raw = os.getenv("XUNTU_LICENSE_PRIVATE_KEY", "").strip()
    if not raw:
        raise SystemExit(
            "请通过 --private-key-file、--private-key 或环境变量 XUNTU_LICENSE_PRIVATE_KEY 提供 32 字节私钥种子"
        )
    return decode_key_bytes(raw)


def _cmd_keygen(args: argparse.Namespace) -> int:
    seed, pub = ed25519.generate_keypair()
    seed_b64 = b64url_encode(seed)
    pub_b64 = b64url_encode(pub)
    kid = args.kid.strip() or "k1"

    if args.out_private_file:
        out_path = Path(args.out_private_file).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(seed_b64 + "\n", encoding="utf-8")
        try:
            os.chmod(out_path, 0o600)
        except OSError:
            pass
        print(f"[已保存私钥种子] {out_path}（请妥善离线备份，严禁提交到 Git！）")
    else:
        print(f"PRIVATE_SEED ({kid}) [绝密·仅保存在本地密码管理器]:\n{seed_b64}\n")

    print(f"PUBLIC_KEY ({kid}) [可安全内置到桌面客户端]:\n{pub_b64}\n")
    print("将公钥填入 src/xuntu/core/license.py 的 EMBEDDED_PUBLIC_KEYS：")
    print(f'EMBEDDED_PUBLIC_KEYS = {{"{kid}": "{pub_b64}"}}')
    return 0


def _cmd_issue(args: argparse.Namespace) -> int:
    seed = _read_private_seed(args)
    expires_at: int | None = None
    if args.days is not None:
        if args.days <= 0:
            raise SystemExit("--days 必须大于 0")
        expires_at = int(time.time()) + int(args.days) * 86400
    features = (
        [part.strip() for part in args.features.split(",") if part.strip()]
        if args.features
        else None
    )
    key = issue_license_key(
        private_seed=seed,
        plan=args.plan,
        holder_name=args.name or "",
        holder_email=args.email or "",
        features=features,
        expires_at=expires_at,
        seats=args.seats,
        key_id=args.kid,
        license_id=args.license_id or None,
    )
    print(key)
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    pub_raw = (args.public_key or os.getenv("XUNTU_LICENSE_PUBLIC_KEY", "")).strip()
    if not pub_raw:
        raise SystemExit("请通过 --public-key 或环境变量 XUNTU_LICENSE_PUBLIC_KEY 提供公钥")
    pub_bytes = decode_key_bytes(pub_raw)
    try:
        info = verify_license_key(args.key, public_keys={args.kid: pub_bytes})
    except LicenseError as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0 if info["is_pro"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Xuntu 离线 Ed25519 桌面端授权码管理工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser("keygen", help="生成新的 Ed25519 公私钥对")
    p_gen.add_argument("--kid", default="k1", help="密钥 ID（默认 k1）")
    p_gen.add_argument(
        "--out-private-file",
        default="",
        help="将私钥种子直接写入本地文件（如 ~/.xuntu-keys/k1.ed25519.key）",
    )
    p_gen.set_defaults(func=_cmd_keygen)

    p_issue = sub.add_parser("issue", help="使用本地私钥离线签发授权码")
    p_issue.add_argument(
        "--private-key",
        default="",
        help="Base64url/Hex 格式的 32 字节私钥种子，写成 --private-key=<值>（值可能以 - 开头）",
    )
    p_issue.add_argument("--private-key-file", default="", help="包含私钥种子的本地文件路径")
    p_issue.add_argument(
        "--plan",
        choices=sorted(DEFAULT_PLAN_FEATURES.keys()),
        default="pro_lifetime",
        help="授权方案（默认 pro_lifetime）",
    )
    p_issue.add_argument("--name", default="", help="购买者称呼 / 昵称")
    p_issue.add_argument("--email", default="", help="购买者邮箱或订单标识")
    p_issue.add_argument("--days", type=int, default=None, help="有效天数（省略表示永久买断）")
    p_issue.add_argument("--seats", type=int, default=1, help="席位数（默认 1）")
    p_issue.add_argument("--kid", default="k1", help="密钥 ID（默认 k1）")
    p_issue.add_argument("--license-id", default="", help="自定义授权编号（默认随机生成）")
    p_issue.add_argument("--features", default="", help="逗号分隔的特性列表（省略则使用方案默认）")
    p_issue.set_defaults(func=_cmd_issue)

    p_verify = sub.add_parser("verify", help="离线校验授权码签名与内容")
    p_verify.add_argument(
        "--public-key",
        default="",
        help="Base64url/Hex 格式的 32 字节公钥，写成 --public-key=<值>（值可能以 - 开头）",
    )
    p_verify.add_argument("--kid", default="k1", help="密钥 ID（默认 k1）")
    p_verify.add_argument("--key", required=True, help="待校验的 XUNTU1.... 授权码")
    p_verify.set_defaults(func=_cmd_verify)

    # Piped output uses the locale code page on Windows; never crash on the Chinese notices.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
