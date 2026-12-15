"""Native LaTeX (.tex) source parser emitting canonical web-snapshot@1 blocks."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from xuntu.parsing.web_snapshot import (
    build_web_snapshot,
    normalize_multiline,
    normalize_whitespace,
)

_LATEX_HEADING_LEVELS = {
    "part": 1,
    "chapter": 1,
    "section": 1,
    "subsection": 2,
    "subsubsection": 3,
    "paragraph": 4,
}
_LATEX_MATH_ENVS = frozenset(
    {
        "equation",
        "equation*",
        "align",
        "align*",
        "gather",
        "gather*",
        "multline",
        "multline*",
        "eqnarray",
        "eqnarray*",
        "displaymath",
    }
)
_LATEX_CODE_ENVS = frozenset({"verbatim", "lstlisting", "minted"})
_LATEX_CALLOUT_ENVS = frozenset(
    {"theorem", "lemma", "proposition", "corollary", "definition", "proof", "remark"}
)


def _strip_latex_comments(text: str) -> str:
    out_lines: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        buf: list[str] = []
        escaped = False
        for ch in line:
            if escaped:
                buf.append(ch)
                escaped = False
                continue
            if ch == "\\":
                buf.append(ch)
                escaped = True
                continue
            if ch == "%":
                break
            buf.append(ch)
        out_lines.append("".join(buf))
    return "\n".join(out_lines)


def _extract_braced_arg(text: str, start: int) -> tuple[str, int] | None:
    """Read `{...}` starting at index `start`, handling nested braces."""
    n = len(text)
    pos = start
    while pos < n and text[pos].isspace():
        pos += 1
    if pos >= n or text[pos] != "{":
        return None
    depth = 0
    pos += 1
    content_start = pos
    while pos < n:
        ch = text[pos]
        if ch == "\\" and pos + 1 < n:
            pos += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            if depth == 0:
                return text[content_start:pos], pos + 1
            depth -= 1
        pos += 1
    return None


def _clean_latex_inline(text: str) -> str:
    """Clean common inline LaTeX formatting macros while preserving $...$ and \\(...\\) math."""
    math_slots: list[str] = []

    def stash(m: re.Match[str]) -> str:
        math_slots.append(m.group(0))
        return f"@@MATH{len(math_slots) - 1}@@"

    protected = re.sub(r"(?<!\\)\$[^$\n]+?(?<!\\)\$|\\\(.+?\\\)", stash, text, flags=re.DOTALL)

    for _ in range(3):
        protected = re.sub(
            r"\\(?:textbf|textit|emph|texttt|textrm|textsf|underline|textsc|mathrm|text)\{([^{}]*)\}",
            r"\1",
            protected,
        )
    protected = re.sub(r"\\href\{[^{}]*\}\{([^{}]*)\}", r"\1", protected)
    protected = re.sub(r"\\url\{([^{}]*)\}", r"\1", protected)
    protected = re.sub(
        r"\\(?:cite|citep|citet|parencite|textcite)\*?(?:\[[^\]]*\])*\{([^{}]*)\}",
        r"[\1]",
        protected,
    )
    protected = re.sub(r"\\(?:ref|eqref|autoref|cref|Cref)\{([^{}]*)\}", r"[\1]", protected)
    protected = re.sub(r"\\(?:label|index|footnote)\{[^{}]*\}", "", protected)
    protected = re.sub(r"\\(?:newline|par)\b", " ", protected)
    protected = protected.replace("\\\\", " ").replace("~", " ")
    protected = protected.replace("``", "“").replace("''", "”")
    protected = (
        protected.replace(r"\%", "%").replace(r"\&", "&").replace(r"\_", "_").replace(r"\#", "#")
    )
    protected = re.sub(r"\\[A-Za-z]+\*?(?:\[[^\]]*\])?", "", protected)
    protected = protected.replace("{", "").replace("}", "")
    cleaned = normalize_whitespace(protected)

    for idx, expr in enumerate(math_slots):
        cleaned = cleaned.replace(f"@@MATH{idx}@@", expr)
    return cleaned


def _extract_latex_caption(env_body: str) -> str:
    cap_m = re.search(r"\\caption\*?(?:\[[^\]]*\])?\s*", env_body)
    if not cap_m:
        return ""
    cap_arg = _extract_braced_arg(env_body, cap_m.end())
    return _clean_latex_inline(cap_arg[0]) if cap_arg else ""


def _parse_latex_tabular(body: str) -> dict[str, Any] | None:
    spec = _extract_braced_arg(body, 0)
    content = body[spec[1] :] if spec else body
    content = re.sub(
        r"\\(?:toprule|midrule|bottomrule|hline|cline\{[^{}]*\}|centering)\b", "", content
    )
    raw_rows = [r.strip() for r in re.split(r"\\\\(?:\[[^\]]*\])?", content) if r.strip()]
    parsed_rows: list[list[str]] = []
    for raw_row in raw_rows:
        cells = [_clean_latex_inline(c) for c in re.split(r"(?<!\\)&", raw_row)]
        if any(cells):
            parsed_rows.append(cells)
    if not parsed_rows:
        return None
    ncols = max(len(r) for r in parsed_rows)
    normalized = [r + [""] * (ncols - len(r)) for r in parsed_rows]
    return {"kind": "table", "headers": normalized[0], "rows": normalized[1:]}


def parse_latex_snapshot(
    latex_text: str, *, origin_url: str = "", title_override: str = "", filename: str = ""
) -> dict[str, Any]:
    """Parse LaTeX (.tex) source into canonical web-snapshot@1 blocks."""
    cleaned_full = _strip_latex_comments(latex_text)

    detected_title = ""
    title_m = re.search(r"\\title\*?(?:\[[^\]]*\])?\s*", cleaned_full)
    if title_m:
        braced = _extract_braced_arg(cleaned_full, title_m.end())
        if braced:
            detected_title = _clean_latex_inline(braced[0])

    doc_start = re.search(r"\\begin\{document\}", cleaned_full)
    doc_end = re.search(r"\\end\{document\}", cleaned_full)
    if doc_start:
        body = cleaned_full[doc_start.end() : doc_end.start() if doc_end else len(cleaned_full)]
    else:
        body = cleaned_full

    raw_blocks: list[dict[str, Any]] = []
    if detected_title:
        raw_blocks.append({"kind": "heading", "level": 1, "text": detected_title})

    token_re = re.compile(
        r"\\begin\{(?P<env>[A-Za-z0-9_*]+)\}"
        r"|\\\[(?P<bracket_math>.*?)\\\]"
        r"|\$\$(?P<dollar_math>.*?)\$\$"
        r"|\\(?P<sec>part|chapter|section|subsection|subsubsection|paragraph)\*?(?:\[[^\]]*\])?\s*\{",
        re.DOTALL,
    )

    def flush_prose(chunk: str) -> None:
        chunk = re.sub(
            r"\\(?:maketitle|tableofcontents|clearpage|newpage|vspace\*?\{[^{}]*\}|hspace\*?\{[^{}]*\}|bibliographystyle\{[^{}]*\}|bibliography\{[^{}]*\}|title\*?(?:\[[^\]]*\])?\{[^{}]*\}|author\{[^{}]*\}|date\{[^{}]*\})",
            "",
            chunk,
        )
        for para in re.split(r"\n\s*\n+", chunk):
            text = _clean_latex_inline(para)
            if text:
                raw_blocks.append({"kind": "paragraph", "text": text})

    pos = 0
    n = len(body)
    while pos < n:
        match = token_re.search(body, pos)
        if not match:
            flush_prose(body[pos:])
            break

        if match.start() > pos:
            flush_prose(body[pos : match.start()])

        if match.group("bracket_math") is not None:
            tex = normalize_multiline(match.group("bracket_math"))
            if tex:
                raw_blocks.append({"kind": "math_block", "tex": tex})
            pos = match.end()
            continue

        if match.group("dollar_math") is not None:
            tex = normalize_multiline(match.group("dollar_math"))
            if tex:
                raw_blocks.append({"kind": "math_block", "tex": tex})
            pos = match.end()
            continue

        if match.group("sec") is not None:
            sec_name = match.group("sec")
            brace_pos = match.end() - 1
            extracted = _extract_braced_arg(body, brace_pos)
            if extracted:
                heading_text = _clean_latex_inline(extracted[0])
                if heading_text:
                    raw_blocks.append(
                        {
                            "kind": "heading",
                            "level": _LATEX_HEADING_LEVELS.get(sec_name, 2),
                            "text": heading_text,
                        }
                    )
                pos = extracted[1]
            else:
                pos = match.end()
            continue

        env = match.group("env")
        end_pat = re.compile(rf"\\end\{{{re.escape(env)}\}}")
        end_match = end_pat.search(body, match.end())
        if not end_match:
            pos = match.end()
            continue
        env_body = body[match.end() : end_match.start()]
        pos = end_match.end()

        if env in _LATEX_MATH_ENVS:
            clean_env = env.rstrip("*")
            inner = normalize_multiline(env_body)
            if inner:
                if clean_env in {"align", "gather", "multline", "eqnarray"}:
                    tex = f"\\begin{{aligned}}\n{inner}\n\\end{{aligned}}"
                else:
                    tex = inner
                raw_blocks.append({"kind": "math_block", "tex": tex})
        elif env == "abstract":
            raw_blocks.append({"kind": "heading", "level": 2, "text": "Abstract"})
            flush_prose(env_body)
        elif env in {"itemize", "enumerate"}:
            items = [
                _clean_latex_inline(part)
                for part in re.split(r"\\item(?:\[[^\]]*\])?", env_body)[1:]
            ]
            items = [item for item in items if item]
            if items:
                raw_blocks.append({"kind": "list", "ordered": env == "enumerate", "items": items})
        elif env in _LATEX_CODE_ENVS:
            code = normalize_multiline(env_body)
            if code:
                raw_blocks.append(
                    {
                        "kind": "code_block",
                        "language": "latex",
                        "code": code,
                        "lines": code.split("\n"),
                    }
                )
        elif env in {"quote", "quotation"}:
            text = _clean_latex_inline(env_body)
            if text:
                raw_blocks.append({"kind": "blockquote", "text": text})
        elif env in {"tabular", "tabular*"}:
            tbl = _parse_latex_tabular(env_body)
            if tbl:
                raw_blocks.append(tbl)
        elif env in {"table", "table*"}:
            cap_text = _extract_latex_caption(env_body)
            tab_m = re.search(r"\\begin\{tabular\*?\}(.*?)\\end\{tabular\*?\}", env_body, re.DOTALL)
            tbl = _parse_latex_tabular(tab_m.group(1)) if tab_m else None
            if tbl:
                if cap_text:
                    tbl["caption"] = cap_text
                raw_blocks.append(tbl)
            elif cap_text:
                raw_blocks.append({"kind": "paragraph", "text": f"Table: {cap_text}"})
        elif env in {"figure", "figure*"}:
            cap_text = _extract_latex_caption(env_body)
            img_m = re.search(r"\\includegraphics(?:\[[^\]]*\])?\{([^{}]*)\}", env_body)
            img_ref = img_m.group(1).strip() if img_m else ""
            if cap_text or img_ref:
                raw_blocks.append(
                    {
                        "kind": "figure",
                        "src": "",
                        "alt": img_ref or cap_text,
                        "caption": cap_text or f"Figure ({img_ref})",
                    }
                )
        elif env in _LATEX_CALLOUT_ENVS:
            text = _clean_latex_inline(env_body)
            if text:
                raw_blocks.append({"kind": "blockquote", "text": f"[{env.capitalize()}] {text}"})
        else:
            flush_prose(env_body)

    title = (
        title_override.strip()
        or detected_title
        or (Path(filename).stem if filename else "")
        or "未命名 LaTeX 文档"
    )
    return build_web_snapshot(
        raw_blocks,
        title=title,
        origin_url=origin_url,
        source_format="latex",
        empty_error="未能从 LaTeX 源码中提取到有效正文或公式内容",
    )
