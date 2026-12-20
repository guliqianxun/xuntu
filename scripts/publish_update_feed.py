"""Write the file that installed copies and the website read to find the current release.

Build the installers, publish them as GitHub Release v<version>, then run this and deploy the site:

    uv run python scripts/publish_update_feed.py 0.2.0-beta.4 <folder with the same files>

Every installed copy offers whatever this writes, so it first confirms each file is
downloadable the way installed copies fetch it (through moxunzhi.com and its redirects) and
has the same size as the local one.

Updates download only the blocks that changed. That needs the blockmap of every Windows
installer published next to it (the AppImage carries its own at its end), and the host to
answer a single `Range` request with 206.

The notes shown before updating are this version's section of CHANGELOG.md; a version
without one stops here, so a forgotten `## [未发布]` never goes out as an empty release.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import re
import urllib.error
import urllib.request
import zlib
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FEED_DIR = ROOT / "apps" / "site" / "public" / "updates"
UPDATES = "https://moxunzhi.com/updates/"
PACKAGES = (".exe", ".zip", ".dmg", ".deb", ".AppImage", ".tar.gz")
# electron-updater asks for a different name per platform and picks its file by extension.
FEED_NAMES = ("latest.yml", "latest-linux.yml", "latest-mac.yml")
VERSION = re.compile(r"\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?")
# A backtick fence's info string has no backticks, so "```uv``` …" is inline code, not a fence.
FENCE = re.compile(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})")


def check_version(version: str) -> None:
    if not VERSION.fullmatch(version):
        raise SystemExit(f"不是有效的版本号：{version}")


def embedded_blockmap_size(path: Path) -> int:
    """electron-builder appends a deflated blockmap and its 4-byte length to every AppImage."""
    with path.open("rb") as stream:
        stream.seek(0, 2)
        total = stream.tell()
        if total > 4:
            stream.seek(total - 4)
            size = int.from_bytes(stream.read(4), "big")
            if 0 < size <= total - 4:
                stream.seek(total - 4 - size)
                try:
                    json.loads(zlib.decompress(stream.read(size), wbits=-15))
                    return size
                except (zlib.error, ValueError):
                    pass
    raise SystemExit(f"{path.name} 末尾没有 blockmap，增量更新会失效，已停止")


def check_blockmap_file(path: Path) -> None:
    """electron-updater gunzips and parses the blockmap published next to the Windows installer."""
    try:
        json.loads(gzip.decompress(path.read_bytes()))
    except FileNotFoundError:
        raise SystemExit(f"缺少 {path.name}，增量更新会失效，已停止") from None
    except (OSError, EOFError, ValueError, zlib.error):
        raise SystemExit(f"{path.name} 读不出来，增量更新会失效，已停止") from None


def _section_headings(lines: list[str], name: str) -> list[int]:
    """Indexes of the `## [` lines that are not inside a ``` or ~~~ code block."""
    fence, opened = "", 0
    found: list[int] = []
    for i, line in enumerate(lines):
        mark = FENCE.match(line)
        if fence:
            if mark and mark.group(1)[0] == fence[0] and len(mark.group(1)) >= len(fence):
                if not line[mark.end() :].strip():
                    fence = ""
        elif mark:
            fence, opened = mark.group(1), i
        elif line.startswith("## ["):
            found.append(i)
    if fence:
        # Everything after it would be code: some section would take the rest of the file.
        raise SystemExit(f"{name} 第 {opened + 1} 行的代码块没有关上，已停止")
    return found


def extract_release_notes(version: str, changelog: Path) -> str:
    """The Markdown under `## [<version>]`, up to the next `## [` heading outside a code block."""
    check_version(version)
    try:
        text = changelog.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise SystemExit(f"找不到 {changelog}，没有更新说明，已停止") from None
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    headings = _section_headings(lines, changelog.name)
    heading = re.compile(rf"## \[{re.escape(version)}\](?:\s*-\s*.*)?")
    start = next((i + 1 for i in headings if heading.fullmatch(lines[i].rstrip())), None)
    if start is None:
        raise SystemExit(
            f"{changelog.name} 里没有 ## [{version}] 这一节，先把「未发布」改成这个版本号"
        )
    end = next((i for i in headings if i >= start), len(lines))
    notes = "\n".join(lines[start:end]).strip()
    if not notes:
        raise SystemExit(f"{changelog.name} 里 ## [{version}] 这一节是空的，已停止")
    return notes


def build_feed(version: str, folder: Path, notes: str) -> dict[str, object]:
    check_version(version)
    files: list[dict[str, object]] = []
    for path in sorted(folder.iterdir()):
        if not path.name.endswith(PACKAGES):
            continue
        if f"_{version}_" not in path.name:
            raise SystemExit(f"{path.name} 不是 {version} 的安装包")
        if path.name.endswith("-setup.exe"):
            check_blockmap_file(folder / f"{path.name}.blockmap")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha512").digest()
        item: dict[str, object] = {
            "url": f"download/v{version}/{path.name}",
            "sha512": base64.b64encode(digest).decode("ascii"),
            "size": path.stat().st_size,
        }
        if path.name.endswith(".AppImage"):
            # Read by electron-updater to find the new blockmap inside the remote AppImage.
            item["blockMapSize"] = embedded_blockmap_size(path)
        files.append(item)
    if not any(str(item["url"]).endswith("-setup.exe") for item in files):
        raise SystemExit(f"{folder} 里没有 Windows 安装包，已停止")
    return {
        "version": version,
        "files": files,
        "releaseDate": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "releaseNotes": notes,
    }


def check_downloads(feed: dict[str, object], folder: Path) -> None:
    files = feed["files"]
    assert isinstance(files, list)
    expected: list[tuple[str, int]] = []
    for item in files:
        expected.append((item["url"], item["size"]))
        if item["url"].endswith("-setup.exe"):
            name = f"{item['url'].rsplit('/', 1)[1]}.blockmap"
            expected.append((f"{item['url']}.blockmap", (folder / name).stat().st_size))
    for relative, local_size in expected:
        url = f"{UPDATES}{relative}"
        # Cloudflare in front of moxunzhi.com answers 403 to urllib's default User-Agent.
        headers = {"Range": "bytes=0-0", "User-Agent": "xuntu-update-feed-check"}
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                status = response.status
                content_range = response.headers.get("Content-Range") or ""
        except urllib.error.HTTPError as error:
            raise SystemExit(f"{url} 返回 {error.code}，已停止") from error
        if status != 206:
            raise SystemExit(f"{url} 对 Range 请求返回 {status} 而不是 206，增量更新会失效")
        match = re.fullmatch(r"bytes 0-0/(\d+)", content_range.strip())
        if not match:
            raise SystemExit(f"{url} 的 Content-Range 是 {content_range!r}，看不出文件大小")
        size = int(match.group(1))
        if size != local_size:
            raise SystemExit(f"{url} 的大小是 {size}，本地是 {local_size}，不是同一个文件")
        print(f"ok  {url}")


def write_feed(feed: dict[str, object], output_dir: Path = FEED_DIR) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    # JSON is valid YAML, so the website can read the same file without a YAML parser.
    text = json.dumps(feed, indent=2, ensure_ascii=False) + "\n"
    for name in FEED_NAMES:
        (output_dir / name).write_text(text, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("version")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--output-dir", type=Path, default=FEED_DIR)
    parser.add_argument("--changelog", type=Path, default=ROOT / "CHANGELOG.md")
    # For `gh release --notes-file`; keep it out of the folder that is uploaded.
    parser.add_argument("--notes-output", type=Path)
    parser.add_argument("--skip-remote-check", action="store_true")
    args = parser.parse_args(argv)
    notes = extract_release_notes(args.version, args.changelog)
    feed = build_feed(args.version, args.folder, notes)
    if not args.skip_remote_check:
        check_downloads(feed, args.folder)
    if args.notes_output:
        # Before the feeds: a release whose notes cannot be written must not go out.
        args.notes_output.parent.mkdir(parents=True, exist_ok=True)
        args.notes_output.write_text(notes + "\n", encoding="utf-8", newline="\n")
    write_feed(feed, args.output_dir)
    print(f"已写入 {args.output_dir}，部署官网后生效")


if __name__ == "__main__":
    main()
