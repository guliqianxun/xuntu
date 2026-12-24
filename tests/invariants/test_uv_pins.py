"""Invariant: setup-uv is pinned to a full version or SHA; neither it nor the uv image pins uv.

Rule: AGENTS.md §8「CI / Docker `uv` 与 GitHub Actions 约束」. Incident: fa9280f — the workflows used
`astral-sh/setup-uv@v10` (a tag that does not exist since v8) with `version: '0.9.21'`, and GitLab
CI / Docker pinned `ghcr.io/astral-sh/uv:0.9.21…`.

Every setup-uv and uv image reference is checked against the forms the rule allows; anything else,
including a tag or version given through a variable, is a violation, because what it pins cannot be
read here.

Not checked: a uv version fixed in an install command (`pip install uv==…`, a versioned install
script or release download, `uv self update <version>`). That can only be done by listing the ways
to write it: the attempt broke twice in review while being fixed, and no such line was found in the
history of this repository's CI and Docker files. If one ever appears, add a check from that sample.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

RULE = "uv-pins"
ROOT = Path(__file__).resolve().parents[2]
Violation = tuple[str, str, int, str]
# Only for walking a tree without git (GitLab's slim image, a test's temp folder), where a checkout
# holds just the tracked files anyway. Dependency and cache directories, wherever they are.
SKIP_NAMES = {".git", ".venv", "venv", "node_modules", "__pycache__", ".wrangler"}
SKIP_NAMES |= {".uv-cache", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
# Runtime data (AGENTS.md §1), build output and nested checkouts: only these paths from the root,
# since a tracked folder may share the name (apps/desktop/build/ is source).
SKIP_PATHS = {"data", "library", ".local-backups", ".private", ".local-worktrees", "test-results"}
SKIP_PATHS |= {"apps/web/dist", "apps/desktop/dist", "apps/desktop/sidecar"}
SKIP_PATHS |= {"apps/desktop/.pyinstaller"}
# Per-machine overrides, not part of the repository.
LOCAL_ONLY = re.compile(r"Dockerfile\.local|compose\.override\.ya?ml")
DOCKERFILE = re.compile(r"(?:dockerfile|containerfile)(?:\..*)?|.*\.dockerfile", re.I)

SETUP_UV = re.compile(r"(?<![\w.-])astral-sh/setup-uv(?![\w-])(\S*)", re.I)
SETUP_UV_OK = re.compile(r"@(?:v\d+\.\d+\.\d+|[0-9a-f]{40})")
# A `version` / `version-file` key: at the start of a line or a flow mapping entry, quoted or not.
VERSION_INPUT = re.compile(
    r"(?:^|[{,])\s*(?:-\s*)?[\"']?(version(?:-file)?)[\"']?\s*:\s*([^,}#\s]*)"
)
# Not an image: a web address such as github.com/astral-sh/uv or …/astral-sh/uv/<path>.
UV_IMAGE = re.compile(r"(?<![\w.-])(?<!github\.com/)astral-sh/uv(?![\w/-])(\S*)", re.I)
# §8 only forbids fixing the uv version: any literal tag that does not start with one passes.
UV_IMAGE_OK = re.compile(r":(?!v?\d)\w[\w.-]*")
QUOTES = "\"'"
TRAILING = QUOTES + "}),];"  # YAML flow and shell punctuation after a reference
# ponytail: a line scan. Not seen: a YAML anchor or alias carrying `with:` (V10). Reported though
# harmless: a version in an end-of-line comment (F22; stripping those without a YAML parser would
# also hide text after ` #` inside quotes).


def tracked_files(root: Path) -> list[str] | None:
    """The files git tracks under `root`; None when it is not a checkout git can read."""
    if not (root / ".git").exists() or shutil.which("git") is None:
        return None
    listing = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True)
    if listing.returncode:  # git cannot read this checkout (e.g. a worktree's repo out of reach)
        return None
    return listing.stdout.decode("utf-8").split("\0")


def walked_files(root: Path) -> list[str]:
    found: list[str] = []
    for folder, dirs, names in os.walk(root):
        here = Path(folder).relative_to(root).as_posix()
        dirs[:] = [
            d
            for d in dirs
            if d not in SKIP_NAMES and (d if here == "." else f"{here}/{d}") not in SKIP_PATHS
        ]
        found += [(Path(folder) / name).relative_to(root).as_posix() for name in names]
    return found


def config_files(root: Path) -> list[str]:
    """Every YAML file, Dockerfile / Containerfile and .env.example under `root`: those git
    tracks when it is a checkout, so ignored and untracked folders are never entered."""
    paths = tracked_files(root)
    return sorted(
        rel
        for rel in (walked_files(root) if paths is None else paths)
        if (name := rel.rsplit("/", 1)[-1])
        and not LOCAL_ONLY.fullmatch(name)
        and (
            name.lower().endswith((".yml", ".yaml"))
            or DOCKERFILE.fullmatch(name)
            or name == ".env.example"
        )
        and (root / rel).is_file()  # tracked but deleted in the working tree
    )


def step_lines(lines: list[str], at: int) -> range:
    """The lines of the YAML list item (workflow step) that line `at` belongs to."""
    indent = len(lines[at]) - len(lines[at].lstrip())
    start = at
    if not lines[at].lstrip().startswith("-"):
        while start > 0 and (not lines[start].strip() or _indent(lines[start]) >= indent):
            start -= 1
    dash = _indent(lines[start])
    end = at + 1
    while end < len(lines) and (not lines[end].strip() or _indent(lines[end]) > dash):
        end += 1
    return range(start, end)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def check_uv_pins(root: Path) -> tuple[list[str], list[Violation]]:
    """(files scanned, violations) over the YAML and Docker files under `root`."""
    files = config_files(root)
    found: set[Violation] = set()
    for rel in files:
        lines = (root / rel).read_text(encoding="utf-8").splitlines()
        if not rel.endswith(".env.example"):  # its examples are the comments, so they count
            lines = ["" if line.lstrip().startswith("#") else line for line in lines]
        for at, line in enumerate(lines):
            for ref in SETUP_UV.finditer(line):
                if not SETUP_UV_OK.fullmatch(ref[1].rstrip(TRAILING)):
                    message = f"pin setup-uv to a full version (@v10.4.2) or a SHA, not {ref[0]}"
                    found.add((RULE, rel, at + 1, message))
                for number in step_lines(lines, at):
                    for key, value in VERSION_INPUT.findall(lines[number]):
                        if (key, value.strip(QUOTES)) != ("version", "latest"):
                            message = f"setup-uv must not pin uv: drop '{key}: {value}'"
                            found.add((RULE, rel, number + 1, message))
            for ref in UV_IMAGE.finditer(line):
                if not UV_IMAGE_OK.fullmatch(ref[1].rstrip(TRAILING)):
                    message = f"give the uv image a literal tag that is not a uv version: {ref[0]}"
                    found.add((RULE, rel, at + 1, message))
    return files, sorted(found)


def report(violations: list[Violation]) -> str:
    return "\n".join(
        f"{file}:{line} [{rule}] {message}" for rule, file, line, message in violations
    )


# As on fa9280f^ (checks.yml lines 25-27, .gitlab-ci.yml line 29, Dockerfile line 4).
BEFORE_FA9280F = {
    ".github/workflows/checks.yml": """\
    steps:
      - uses: astral-sh/setup-uv@v10
        with:
          version: '0.9.21'
          python-version: '3.12'
      - run: uv sync --frozen --group dev
""",
    ".gitlab-ci.yml": """\
python-check:
  image: ghcr.io/astral-sh/uv:0.9.21-python3.12-bookworm-slim
""",
    "Dockerfile": "# syntax=docker/dockerfile:1\nARG UV_IMAGE=ghcr.io/astral-sh/uv:0.9.21\n",
}


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def test_floating_setup_uv_and_pinned_uv_are_caught(tmp_path: Path) -> None:
    write(tmp_path, BEFORE_FA9280F)
    scanned, violations = check_uv_pins(tmp_path)
    assert len(scanned) == 3
    assert [(rule, file, line) for rule, file, line, _ in violations] == [
        (RULE, ".github/workflows/checks.yml", 2),
        (RULE, ".github/workflows/checks.yml", 4),
        (RULE, ".gitlab-ci.yml", 2),
        (RULE, "Dockerfile", 2),
    ], report(violations)


STEP = "jobs:\n  a:\n    steps:\n"


@pytest.mark.parametrize(
    ("name", "text", "line"),
    [
        # A tag or version given through a variable: what it pins cannot be read here.
        (
            "Dockerfile",
            "ARG UV_VERSION=0.9.21\nARG UV_IMAGE=ghcr.io/astral-sh/uv:${UV_VERSION}\n",
            2,
        ),
        (
            ".gitlab-ci.yml",
            'a:\n  variables:\n    UV_TAG: "0.9"\n  image: ghcr.io/astral-sh/uv:$UV_TAG\n',
            4,
        ),
        (".gitlab-ci.yml", "a:\n  variables:\n    UV_REPO: ghcr.io/astral-sh/uv\n", 3),
        (
            "compose.yaml",
            "services:\n  a:\n    image: ${UV_IMAGE:-ghcr.io/astral-sh/uv:0.9.21}\n",
            3,
        ),
        # Pinned by digest, in any file kind and folder.
        (".gitlab-ci.yml", 'a:\n  image:\n    name: "ghcr.io/astral-sh/uv:0.9.21"\n', 3),
        ("Dockerfile", "FROM ghcr.io/astral-sh/uv@sha256:" + "0" * 64 + "\n", 1),
        ("apps/x/Dockerfile.dev", "COPY --from=ghcr.io/astral-sh/uv:0.9.21 /uv /bin/\n", 1),
        ("tools/ci.dockerfile", "FROM ghcr.io/astral-sh/uv:latest@sha256:" + "0" * 64 + "\n", 1),
        ("docker-compose.dev.yml", "services:\n  a:\n    image: 'ghcr.io/astral-sh/uv:0.9'\n", 3),
        # setup-uv: a floating or variable ref, and a version input in any YAML form.
        (".github/workflows/n.yml", STEP + "      - uses: astral-sh/setup-uv@v10.4\n", 4),
        (".github/workflows/n.yaml", STEP + "      - uses: astral-sh/setup-uv@v10\n", 4),
        (".github/workflows/n.yml", STEP + "      - uses: astral-sh/setup-uv@${{ env.V }}\n", 4),
        (
            ".github/workflows/n.yml",
            STEP
            + "      - uses: astral-sh/setup-uv@v10.4.2\n        with: { version: '0.9.21' }\n",
            5,
        ),
        (
            ".github/workflows/n.yml",
            STEP + "      - with:\n          version-file: pyproject.toml\n"
            "        uses: astral-sh/setup-uv@v10.4.2\n",
            5,
        ),
        (
            ".github/workflows/n.yml",
            STEP
            + "      - uses: astral-sh/setup-uv@v10.4.2\n        with:\n          'version': '0.9.21'\n",
            6,
        ),
        # Wherever the file is: a composite action, a GitLab include, a tracked build/ folder.
        (
            ".github/actions/setup/action.yml",
            "runs:\n  steps:\n    - uses: Astral-sh/setup-uv@v10\n",
            3,
        ),
        (
            "ci/python.yml",
            "py:\n  image: ghcr.io/astral-sh/uv:0.9.21-python3.12-bookworm-slim\n",
            2,
        ),
        ("apps/desktop/build/Dockerfile", "FROM ghcr.io/astral-sh/uv:0.9.21\n", 1),
        ("Containerfile", "FROM GHCR.IO/ASTRAL-SH/UV:0.9.21\n", 1),
        # .env.example: its examples are written as comments, so comments count there.
        (".env.example", "# XUNTU_UV_IMAGE=ghcr.io/astral-sh/uv:0.9.21\n", 1),
    ],
)
def test_every_form_the_rule_does_not_allow_is_caught(
    tmp_path: Path, name: str, text: str, line: int
) -> None:
    write(tmp_path, {name: text})
    _, violations = check_uv_pins(tmp_path)
    assert [(rule, file, at) for rule, file, at, _ in violations] == [(RULE, name, line)], report(
        violations
    )


def test_allowed_forms_pass(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            ".github/workflows/a.yml": STEP + '      - uses: "astral-sh/setup-uv@v10.4.2"\n'
            "        with:\n          python-version: '3.12'\n          version: latest\n"
            "      - uses: astral-sh/setup-uv@" + "a" * 40 + "\n",
            "Dockerfile": "ARG UV_IMAGE=ghcr.io/astral-sh/uv:latest\nFROM ${UV_IMAGE}\n"
            "ARG P=https://github.com/astral-sh/python-build-standalone/releases\n",
            "compose.yaml": "x:\n  image: ${XUNTU_UV_IMAGE:-ghcr.io/astral-sh/uv:latest}\n",
            ".gitlab-ci.yml": 'a:\n  image: "ghcr.io/astral-sh/uv:python3.12-bookworm-slim"\n',
            "compose.override.yaml": "x:\n  image: ghcr.io/astral-sh/uv:0.9.21\n",
            "node_modules/x/Dockerfile": "FROM ghcr.io/astral-sh/uv:0.9.21\n",
            # Web addresses, and shell punctuation after an image.
            "apps/x/Dockerfile": "RUN curl -LsSf https://github.com/astral-sh/uv/releases/latest/download/uv.sh\n"
            "LABEL source=https://github.com/astral-sh/uv\n"
            "RUN curl -LsSf https://raw.githubusercontent.com/astral-sh/uv/main/scripts/x.sh\n"
            "RUN docker pull ghcr.io/astral-sh/uv:latest; echo ok\n",
            ".github/workflows/c.yml": STEP
            + "      - { uses: astral-sh/setup-uv@v10.4.2, with: { python-version: '3.12' } }\n"
            "      - {uses: astral-sh/setup-uv@v10.4.2}\n"
            "      - name: uv (version: 3.12)\n        uses: astral-sh/setup-uv@v10.4.2\n",
            # Tags that fix a base image, not uv; and whole-line comments in YAML / Dockerfiles.
            "ci/images.yml": "a:\n  image: ghcr.io/astral-sh/uv:python3.12-alpine3.21\n"
            "b:\n  image: ghcr.io/astral-sh/uv:debian-slim\n"
            "  # was ghcr.io/astral-sh/uv:0.9.21 before fa9280f\n",
            ".github/workflows/b.yml": STEP + "      - uses: astral-sh/setup-uv@v10.4.2\n"
            "        with:\n          # version: '0.9.21'\n",
            "Containerfile": "# uv docs: https://astral-sh/uv@main\nFROM ghcr.io/astral-sh/uv:latest\n",
            # Runtime data at the root is never read.
            "data/x.yml": "a:\n  image: ghcr.io/astral-sh/uv:0.9.21\n",
        },
    )
    scanned, violations = check_uv_pins(tmp_path)
    assert violations == [], report(violations)
    assert "data/x.yml" not in scanned and "Containerfile" in scanned


SENTINELS = {".github/workflows/checks.yml", ".gitlab-ci.yml", "Dockerfile", "compose.yaml"}
SENTINELS |= {".env.example", "apps/desktop/Dockerfile.linux"}


def missing_sentinels(scanned: list[str]) -> list[str]:
    return sorted(SENTINELS - set(scanned))


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_checkout_is_scanned_by_what_git_tracks_and_a_tree_without_git_is_walked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = "a:\n  image: ghcr.io/astral-sh/uv:0.9.21\n"
    write(tmp_path, {name: "" for name in SENTINELS})
    write(tmp_path, {"ci/tracked.yml": bad, "ci/deleted.yml": bad, ".gitignore": "data/\n"})
    # Ignored or untracked: runtime data at any depth, a nested worktree, private folders.
    others = ["data/x.yml", "apps/desktop/data/x.yml", "nested/checkout/ci.yml"]
    others += [".aws/x.yml", "runtime-data/x.yml"]
    write(tmp_path, {name: bad for name in others})
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "--", ".gitignore", "ci", *SENTINELS)
    (tmp_path / "ci" / "deleted.yml").unlink()  # tracked, then deleted in the working tree

    scanned, violations = check_uv_pins(tmp_path)
    assert scanned == sorted([*SENTINELS, "ci/tracked.yml"]), scanned
    assert [(file, line) for _, file, line, _ in violations] == [("ci/tracked.yml", 2)]
    assert missing_sentinels(scanned) == []

    monkeypatch.setattr(shutil, "which", lambda name: None)  # no git: walk the tree instead
    walked, _ = check_uv_pins(tmp_path)
    assert {"ci/tracked.yml", "apps/desktop/data/x.yml", ".aws/x.yml"} <= set(walked)
    assert "data/x.yml" not in walked and missing_sentinels(walked) == []
    (tmp_path / ".github" / "workflows" / "checks.yml").unlink()
    assert missing_sentinels(check_uv_pins(tmp_path)[0]) == [".github/workflows/checks.yml"]


def test_a_checkout_git_cannot_read_is_walked(tmp_path: Path) -> None:
    """`.git` is there but git fails on it (a worktree whose main repo is out of reach)."""
    write(tmp_path, {".git": "gitdir: /nonexistent/worktrees/x\n", "Dockerfile": BAD_DOCKERFILE})
    scanned, violations = check_uv_pins(tmp_path)
    assert scanned == ["Dockerfile"] and [(f, n) for _, f, n, _ in violations] == [
        ("Dockerfile", 1)
    ]


BAD_DOCKERFILE = "FROM ghcr.io/astral-sh/uv:0.9.21\n"


def test_main_ci_and_docker_files_pass() -> None:
    scanned, violations = check_uv_pins(ROOT)
    missing = missing_sentinels(scanned)
    assert not missing, f"{missing} not scanned: the scan is looking in the wrong place"
    assert not violations, report(violations)
