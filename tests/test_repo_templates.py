import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / ".gitlab"
ISSUE = "issue_templates/Default.md"
BUG = "issue_templates/Bug.md"
MR = "merge_request_templates/Default.md"


def _visible(path: str) -> str:
    """The template as GitLab renders it: no HTML comments, no code."""
    text = (ROOT / path).read_text(encoding="utf-8")
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    return re.sub(r"`[^`\n]*`", "", text)


@pytest.mark.parametrize(
    ("path", "sections"),
    [
        (
            ISSUE,
            ["## Background", "## Proposal", "### Alternatives", "### Out of scope",
             "### Open questions", "## Acceptance criteria",
             "| # | Criterion | How to verify | Pass condition |", "**Automated tests**",
             "**Manual verification**", "**Definition of done**"],
        ),
        (
            BUG,
            ["## Description", "## Steps to reproduce", "**Expected**", "**Actual**",
             "## Environment", "## Logs and screenshots", "## Acceptance criteria",
             "| # | Criterion | How to verify | Pass condition |", "**Definition of done**"],
        ),
        (
            MR,
            ["Closes #", "## Summary", "## User-facing changes", "## Breaking changes",
             "## Deviations from the issue", "## Notes for reviewers", "## Evidence",
             "### Version", "### Steps to reproduce", "### Acceptance criteria",
             "| # | Test | Before | After | Evidence |", "### Test results", "### Screenshots",
             "### Failure cases", "| Scenario | How | Result |", "## Review summary",
             "## Not verified", "## Checklist"],
        ),
    ],
)
def test_template_has_every_section(path: str, sections: list[str]) -> None:
    # Collapse runs of spaces so a formatter padding table columns doesn't matter.
    lines = [re.sub(r" +", " ", line) for line in _visible(path).splitlines()]
    assert [s for s in sections if not any(line.startswith(s) for line in lines)] == []


@pytest.mark.parametrize("path", [ISSUE, BUG, MR])
def test_template_stands_alone(path: str) -> None:
    # Everything a contributor needs is in the template; CHANGELOG.md is a file
    # to edit, not a document to read.
    text = (ROOT / path).read_text(encoding="utf-8")
    refs = re.findall(r"[\w.-]+\.md\b|§\s*\d+", text, flags=re.ASCII)
    assert [r for r in refs if r != "CHANGELOG.md"] == []


@pytest.mark.parametrize("path", [ISSUE, BUG, MR])
def test_placeholders_survive_rendering(path: str) -> None:
    # GitLab strips a bare <word> as an HTML tag, so the placeholder vanishes.
    assert re.findall(r"<[^>\n]*>", _visible(path)) == []
