"""Write the file that installed copies and the website read to find the current release.

Build the installers, publish them as GitHub Release v<version>, then run this and deploy the site:

    uv run python scripts/publish_update_feed.py 0.2.0-beta.4 <folder with the same files>

Every installed copy offers whatever this writes, so it first confirms each file is
downloadable from the release and has the same size as the local one.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

FEED_DIR = Path(__file__).resolve().parents[1] / "apps" / "site" / "public" / "updates"
RELEASES = "https://github.com/guliqianxun/xuntu/releases/download"
PACKAGES = (".exe", ".zip", ".dmg", ".deb", ".AppImage", ".tar.gz")
# electron-updater asks for a different name per platform and picks its file by extension.
FEED_NAMES = ("latest.yml", "latest-linux.yml", "latest-mac.yml")


def build_feed(version: str, folder: Path) -> dict[str, object]:
    if not re.fullmatch(r"\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?", version):
        raise SystemExit(f"不是有效的版本号：{version}")
    files: list[dict[str, object]] = []
    for path in sorted(folder.iterdir()):
        if not path.name.endswith(PACKAGES):
            continue
        if f"_{version}_" not in path.name:
            raise SystemExit(f"{path.name} 不是 {version} 的安装包")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha512").digest()
        files.append(
            {
                "url": f"download/v{version}/{path.name}",
                "sha512": base64.b64encode(digest).decode("ascii"),
                "size": path.stat().st_size,
            }
        )
    if not any(str(item["url"]).endswith("-setup.exe") for item in files):
        raise SystemExit(f"{folder} 里没有 Windows 安装包，已停止")
    return {
        "version": version,
        "files": files,
        "releaseDate": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
    }


def check_downloads(feed: dict[str, object]) -> None:
    files = feed["files"]
    assert isinstance(files, list)
    for item in files:
        url = f"{RELEASES}/{item['url'].removeprefix('download/')}"
        request = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(request, timeout=60) as response:
            size = int(response.headers.get("Content-Length") or 0)
        if size != item["size"]:
            raise SystemExit(f"{url} 的大小是 {size}，本地是 {item['size']}，不是同一个文件")
        print(f"ok  {url}")


def write_feed(feed: dict[str, object], output_dir: Path = FEED_DIR) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    # JSON is valid YAML, so the website can read the same file without a YAML parser.
    text = json.dumps(feed, indent=2) + "\n"
    for name in FEED_NAMES:
        (output_dir / name).write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("version")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--output-dir", type=Path, default=FEED_DIR)
    parser.add_argument("--skip-remote-check", action="store_true")
    args = parser.parse_args(argv)
    feed = build_feed(args.version, args.folder)
    if not args.skip_remote_check:
        check_downloads(feed)
    write_feed(feed, args.output_dir)
    print(f"已写入 {args.output_dir}，部署官网后生效")


if __name__ == "__main__":
    main()
