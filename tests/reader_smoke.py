"""Real-browser smoke for the PDF reader and the web-article reader.

Runs only against a throw-away synthetic data directory, never the repository's ./data.
Needs a Python with `playwright` installed and a local Chrome; the backend is started
through `uv run`.

    python tests/reader_smoke.py <work-dir> --label before
    ... refactor, then `npm run build` in apps/web ...
    python tests/reader_smoke.py <work-dir> --label after
    diff -r <work-dir>/before <work-dir>/after      # *.txt must be identical

Each checkpoint writes a screenshot and a normalised DOM outline (tags, classes, roles,
labels, own text). A behaviour-preserving refactor leaves every outline byte-identical;
any uncaught page error or console error fails the run.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import Locator, Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]

ARTICLE = """# Synthetic web article

Intro paragraph with a distinctive phrase alpha-bravo-charlie for selection tests.

## Method

The method section explains the synthetic procedure in two sentences. It has enough words to select.

- first bullet item
- second bullet item

| metric | value |
| --- | --- |
| accuracy | 0.91 |

```python
print("synthetic")
```

## Result

Inline math $E = mc^2$ and a block:

$$a^2 + b^2 = c^2$$

Closing paragraph delta-echo-foxtrot.
"""

# Ids, blob URLs and inline geometry are left out on purpose: they change with component
# tree position (useId) or sub-pixel layout, not with behaviour.
OUTLINE_JS = r"""
(root) => {
  const kept = ['role', 'aria-label', 'title', 'type', 'popover', 'open', 'disabled',
    'aria-pressed', 'aria-selected', 'aria-expanded', 'aria-current', 'hidden', 'placeholder'];
  const lines = [];
  const walk = (el, depth) => {
    const cls = typeof el.className === 'string' && el.className.trim()
      ? '.' + el.className.trim().split(/\s+/).join('.') : '';
    const attrs = kept.filter((a) => el.hasAttribute(a))
      .map((a) => '[' + a + '=' + el.getAttribute(a) + ']').join('');
    const own = [...el.childNodes].filter((n) => n.nodeType === 3)
      .map((n) => n.textContent.trim()).filter(Boolean).join(' ');
    lines.push('  '.repeat(depth) + el.tagName.toLowerCase() + cls + attrs + (own ? ' "' + own + '"' : ''));
    for (const child of el.children) walk(child, depth + 1);
  };
  walk(root, 0);
  return lines.join(String.fromCharCode(10));
}
"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def call(base: str, path: str, body: dict | None = None):
    request = urllib.request.Request(
        base + path,
        data=None if body is None else json.dumps(body).encode(),
        method="GET" if body is None else "POST",
        headers={"Content-Type": "application/json", "Origin": base},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


class Recorder:
    def __init__(self, page: Page, out: Path):
        self.page, self.out, self.count = page, out, 0
        self.failures: list[str] = []

    def snap(self, name: str) -> None:
        self.count += 1
        stem = f"{self.count:02d}-{name}"
        self.page.wait_for_timeout(400)  # let transitions and async saves settle
        # Jump targets flash for 1.6 s; never capture while that timer is still pending.
        self.page.wait_for_function("() => !document.querySelector('.is-flashing')")
        self.page.screenshot(path=str(self.out / f"{stem}.png"))
        outline = self.page.evaluate(OUTLINE_JS, self.page.query_selector("body"))
        (self.out / f"{stem}.txt").write_text(outline + "\n", encoding="utf-8")
        print(f"  checkpoint {stem}", flush=True)


def drag_select(page: Page, locator) -> None:
    box = locator.bounding_box()
    assert box, "selection target is not visible"
    y = box["y"] + box["height"] / 2
    page.mouse.move(box["x"] + 2, y)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] - 2, y, steps=8)
    page.mouse.up()


def step(rec: Recorder, name: str, action) -> None:
    """Run one interaction and checkpoint it; a broken step is reported, not fatal."""
    try:
        action()
    except Exception as error:  # noqa: BLE001 - every later step is still worth recording
        rec.failures.append(f"{name}: {str(error).splitlines()[0]}")
    rec.snap(name)


def drive_notes(rec: Recorder, sidebar: Locator, kind: str) -> None:
    """The notes list, the two other views, and the way back from each with a draft intact."""
    draft = sidebar.get_by_label("随手记笔记输入")

    def arrange(view):
        sidebar.get_by_role("button", name="换种方式整理").click()
        sidebar.locator(".reading-arrange-menu button", has_text=view).click()

    def back():
        sidebar.get_by_role("button", name="返回笔记").click()
        assert draft.input_value() == "half a note", "the draft was lost"

    step(rec, f"{kind}-notes", lambda: sidebar.get_by_role("tab", name="笔记").click())
    step(rec, f"{kind}-notes-draft", lambda: draft.fill("half a note"))
    step(rec, f"{kind}-framework", lambda: arrange("论点框架"))
    step(rec, f"{kind}-framework-back", back)
    step(rec, f"{kind}-whiteboard", lambda: arrange("白板"))
    step(rec, f"{kind}-whiteboard-back", back)


def drive_pdf(page: Page, rec: Recorder, base: str, paper_id: str) -> None:
    toolbar = page.get_by_role("toolbar", name="PDF 阅读工具")
    sidebar = page.locator("aside.paper-reader-notes")

    def line(number):
        return page.locator(".textLayer span", has_text=f"Synthetic evidence page {number}").first

    def open_reader():
        page.goto(f"{base}/?paper={paper_id}")
        page.wait_for_function(
            "() => { const c = document.querySelector('.react-pdf__Page__canvas');"
            " return c && c.width > 0; }"
        )
        page.wait_for_load_state("networkidle")
        page.locator(".textLayer span").first.wait_for()

    def synced():
        toolbar.locator(".paper-reader-sync[title=标注已同步]").wait_for()

    def open_sidebar():
        page.get_by_role("button", name="打开阅读侧栏").click()

    step(rec, "pdf-open", open_reader)
    step(rec, "pdf-sidebar-opened", open_sidebar)
    step(rec, "pdf-text-selected", lambda: drag_select(page, line(1)))
    step(
        rec,
        "pdf-highlight-created",
        lambda: (page.get_by_role("button", name="创建黄色高亮").click(), synced()),
    )
    step(rec, "pdf-annotations-tab", lambda: sidebar.get_by_role("tab", name="所有标注").click())
    step(
        rec,
        "pdf-annotation-selected",
        lambda: sidebar.locator(".paper-highlights-list button").first.click(),
    )
    step(
        rec,
        "pdf-editor-recolor",
        lambda: (sidebar.get_by_role("button", name="改为红色高亮").click(), synced()),
    )
    step(
        rec,
        "pdf-editor-comment",
        lambda: (
            sidebar.get_by_label("当前高亮的批注").fill("edited in sidebar"),
            sidebar.locator(".highlight-editor blockquote").click(),
            page.wait_for_timeout(1500),
            synced(),
        ),
    )
    step(rec, "pdf-context-menu", lambda: line(1).click(button="right"))
    step(rec, "pdf-context-menu-closed", lambda: page.keyboard.press("Escape"))

    def comment_on_second_page():
        line(2).scroll_into_view_if_needed()
        drag_select(page, line(2))
        page.get_by_role("button", name="批注", exact=True).click()
        page.wait_for_function("() => document.activeElement?.tagName === 'TEXTAREA'")
        page.keyboard.type("smoke comment")
        sidebar.locator(".highlight-editor blockquote").click()  # the editor saves on blur
        page.wait_for_timeout(1500)
        synced()

    step(rec, "pdf-comment-saved", comment_on_second_page)

    def shortcut_highlight():
        line(3).scroll_into_view_if_needed()
        drag_select(page, line(3))
        page.keyboard.press("3")
        synced()

    step(rec, "pdf-shortcut-highlight", shortcut_highlight)
    step(
        rec,
        "pdf-context-recolor",
        lambda: (
            line(3).click(button="right"),
            page.get_by_role("button", name="改为蓝色", exact=True).click(),
            synced(),
        ),
    )
    step(rec, "pdf-filter-chip", lambda: sidebar.locator(".annotations-filter-chip").nth(1).click())
    step(
        rec,
        "pdf-filter-chip-reset",
        lambda: sidebar.locator(".annotations-filter-chip").nth(0).click(),
    )
    step(
        rec,
        "pdf-context-delete",
        lambda: (
            line(3).click(button="right"),
            page.locator(".pdf-context-item.is-danger").click(),
            synced(),
        ),
    )
    step(
        rec,
        "pdf-annotation-filter",
        lambda: sidebar.get_by_placeholder("搜索摘录或批注…").fill("page 2"),
    )
    step(
        rec,
        "pdf-annotation-filter-cleared",
        lambda: sidebar.get_by_placeholder("搜索摘录或批注…").fill(""),
    )
    step(
        rec,
        "pdf-page-input",
        lambda: (
            toolbar.get_by_label("页码").fill("5"),
            page.keyboard.press("Enter"),
            page.wait_for_timeout(800),
        ),
    )
    step(
        rec,
        "pdf-next-page",
        lambda: (toolbar.get_by_role("button", name="下一页").click(), page.wait_for_timeout(800)),
    )
    step(
        rec,
        "pdf-zoom-125",
        lambda: (
            toolbar.get_by_label("缩放比例").select_option(label="125%"),
            page.wait_for_timeout(1200),
        ),
    )
    step(
        rec,
        "pdf-zoom-fit",
        lambda: (
            toolbar.get_by_label("缩放比例").select_option(label="最佳宽度"),
            page.wait_for_timeout(1200),
        ),
    )
    step(
        rec,
        "pdf-view-split",
        lambda: (
            toolbar.get_by_role("button", name="原文对照").click(),
            page.wait_for_timeout(800),
        ),
    )
    step(
        rec,
        "pdf-view-parsed",
        lambda: (
            toolbar.get_by_role("button", name="解析全文").click(),
            page.wait_for_timeout(800),
        ),
    )
    step(
        rec,
        "pdf-view-pdf",
        lambda: (
            toolbar.get_by_role("button", name="PDF 原文").click(),
            page.wait_for_timeout(800),
        ),
    )
    step(
        rec,
        "pdf-sidebar-reopened",
        lambda: toolbar.get_by_role("button", name="打开阅读侧栏").click(),
    )
    step(rec, "pdf-ink-on", lambda: toolbar.get_by_role("button", name="画笔标注").click())
    step(rec, "pdf-ink-off", lambda: toolbar.get_by_role("button", name="画笔标注").click())

    def draw_area():
        toolbar.get_by_role("button", name="框选区域").click()
        box = page.locator(".paper-reader-canvas").bounding_box()
        assert box
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.move(x - 120, y - 60)
        page.mouse.down()
        page.mouse.move(x + 120, y + 60, steps=8)
        page.mouse.up()

    step(rec, "pdf-area-drawn", draw_area)
    step(rec, "pdf-area-escape", lambda: page.keyboard.press("Escape"))
    step(
        rec,
        "pdf-search",
        lambda: (
            toolbar.get_by_role("button", name="查找正文").click(),
            page.keyboard.type("evidence"),
            page.keyboard.press("Enter"),
            page.wait_for_timeout(1500),
        ),
    )
    step(rec, "pdf-search-closed", lambda: page.keyboard.press("Escape"))
    step(rec, "pdf-tools-popover", lambda: toolbar.get_by_role("button", name="更多工具").click())
    step(rec, "pdf-tools-popover-closed", lambda: page.keyboard.press("Escape"))
    step(
        rec,
        "pdf-materials-add",
        lambda: (
            sidebar.get_by_role("tab", name="图表公式").click(),
            sidebar.get_by_role("button", name="+ 添加").click(),
        ),
    )
    step(
        rec,
        "pdf-outline-jump",
        lambda: (
            sidebar.get_by_role("tab", name="章节").click(),
            sidebar.locator(".pdf-outline-page-chip").nth(8).click(),
            page.wait_for_timeout(800),
        ),
    )
    drive_notes(rec, sidebar, "pdf")
    step(
        rec,
        "pdf-sidebar-collapsed",
        lambda: toolbar.get_by_role("button", name="收起阅读侧栏").click(),
    )
    step(rec, "pdf-reloaded", open_reader)


def drive_web(page: Page, rec: Recorder, base: str, paper_id: str) -> None:
    sidebar = page.locator("aside.paper-reader-notes")

    def paragraph(text):
        return page.locator(".web-block-paragraph span", has_text=text).first

    def open_reader():
        page.goto(f"{base}/?paper={paper_id}")
        page.wait_for_load_state("networkidle")
        page.locator(".web-block-paragraph").first.wait_for()

    def saved():
        page.locator(".paper-reader-sync[title=网页快照与标注已同步保存]").wait_for()

    step(rec, "web-open", open_reader)
    step(
        rec,
        "web-sidebar-opened",
        lambda: page.get_by_role("button", name="打开阅读侧栏").click(),
    )
    step(rec, "web-text-selected", lambda: drag_select(page, paragraph("alpha-bravo-charlie")))
    step(
        rec,
        "web-highlight-created",
        lambda: (page.get_by_role("button", name="创建黄色高亮").click(), saved()),
    )
    step(rec, "web-annotations-tab", lambda: sidebar.get_by_role("tab", name="所有标注").click())
    step(
        rec,
        "web-annotation-selected",
        lambda: sidebar.locator(".web-highlight-list button").first.click(),
    )

    step(
        rec,
        "web-card-recolor",
        lambda: (sidebar.get_by_role("button", name="设为红色").first.click(), saved()),
    )
    step(
        rec,
        "web-card-comment",
        lambda: (
            sidebar.locator("textarea[aria-label^=批注]").first.fill("edited in sidebar"),
            page.keyboard.press("Tab"),
            page.wait_for_timeout(1200),
            saved(),
        ),
    )

    def comment():
        paragraph("delta-echo-foxtrot").scroll_into_view_if_needed()
        drag_select(page, paragraph("delta-echo-foxtrot"))
        page.get_by_role("button", name="批注", exact=True).click()
        page.wait_for_function("() => document.activeElement?.tagName === 'TEXTAREA'")
        page.keyboard.type("smoke comment")
        page.keyboard.press("Control+Enter")
        saved()

    step(rec, "web-comment-saved", comment)
    step(
        rec,
        "web-shortcut-highlight",
        lambda: (
            paragraph("The method section").scroll_into_view_if_needed(),
            drag_select(page, paragraph("The method section")),
            page.keyboard.press("h"),
            saved(),
        ),
    )
    step(
        rec,
        "web-context-menu",
        lambda: page.locator("mark.web-inline-mark").first.click(button="right"),
    )
    step(rec, "web-context-menu-closed", lambda: page.keyboard.press("Escape"))

    def enter_comment():
        item = page.locator(".web-block-list li span", has_text="second bullet item").first
        drag_select(page, item)
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.activeElement?.tagName === 'TEXTAREA'")
        page.keyboard.type("enter note")
        page.keyboard.press("Control+Enter")
        saved()

    step(rec, "web-enter-comment", enter_comment)
    step(rec, "web-filter-chip", lambda: sidebar.locator(".annotations-filter-chip").nth(1).click())
    step(
        rec,
        "web-filter-chip-reset",
        lambda: sidebar.locator(".annotations-filter-chip").nth(0).click(),
    )
    step(
        rec,
        "web-card-delete",
        lambda: (
            sidebar.locator(".web-highlight-card")
            .last.get_by_role("button", name="删除", exact=True)
            .click(),
            saved(),
        ),
    )
    step(rec, "web-code-line", lambda: page.get_by_role("button", name="选择第 1 行代码").click())
    step(rec, "web-code-line-escape", lambda: page.keyboard.press("Escape"))
    step(
        rec,
        "web-table-anchor",
        lambda: (
            page.locator(".web-block-table").hover(),
            page.get_by_role("button", name="选中表格锚点").click(),
        ),
    )
    step(rec, "web-table-anchor-escape", lambda: page.keyboard.press("Escape"))
    step(
        rec,
        "web-math-source",
        lambda: (
            page.locator(".web-block-math").hover(),
            page.get_by_role("button", name="LaTeX 源码").click(),
        ),
    )
    step(
        rec,
        "web-inline-notes-hidden",
        lambda: page.get_by_role("button", name="隐藏页内批注").click(),
    )
    zoom = page.locator("select[aria-label=缩放比例]")
    step(rec, "web-zoom-130", lambda: zoom.select_option(index=3))
    step(rec, "web-zoom-100", lambda: zoom.select_option(index=1))
    step(rec, "web-ink-on", lambda: page.get_by_role("button", name="画笔标注").click())
    step(rec, "web-ink-off", lambda: page.get_by_role("button", name="画笔标注").click())
    step(
        rec,
        "web-search",
        lambda: (
            page.get_by_role("button", name="查找正文").click(),
            page.keyboard.type("synthetic"),
            page.keyboard.press("Enter"),
            page.wait_for_timeout(800),
        ),
    )
    step(rec, "web-search-closed", lambda: page.keyboard.press("Escape"))
    step(rec, "web-tools-popover", lambda: page.get_by_role("button", name="更多工具").click())
    step(rec, "web-tools-popover-closed", lambda: page.keyboard.press("Escape"))
    step(
        rec,
        "web-outline-jump",
        lambda: (
            sidebar.get_by_role("tab", name="章节").click(),
            sidebar.get_by_role("button", name="Result").click(),
            page.wait_for_timeout(600),
        ),
    )
    step(
        rec,
        "web-materials-zoom",
        lambda: (
            sidebar.get_by_role("tab", name="图表公式").click(),
            sidebar.get_by_role("button", name="放大查看").first.click(),
        ),
    )
    step(rec, "web-materials-zoom-closed", lambda: page.keyboard.press("Escape"))
    drive_notes(rec, sidebar, "web")
    step(
        rec,
        "web-sidebar-collapsed",
        lambda: page.get_by_role("button", name="收起阅读侧栏").first.click(),
    )
    step(rec, "web-reloaded", open_reader)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("work_dir", type=Path)
    parser.add_argument("--label", default="run")
    parser.add_argument("--dist", type=Path, default=ROOT / "apps/web/dist")
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()

    work = args.work_dir.resolve()
    assert ROOT / "data" not in [work, *work.parents], "never run against the repository data dir"
    data, out = work / f"data-{args.label}", work / args.label
    for path in (data, out):
        shutil.rmtree(path, ignore_errors=True)
    out.mkdir(parents=True)

    uv = ["uv", "run", "--frozen"]
    fixture = subprocess.run(
        [*uv, "python", "tests/reader_performance_fixture.py", str(data)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        encoding="utf-8",
    )
    pdf_id = json.loads(fixture.stdout.strip().splitlines()[-1])["paper_id"]

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = {
        **os.environ,
        "XUNTU_DATA": str(data),
        "XUNTU_LIBRARY": str(data / "empty-library"),
        "XUNTU_DISABLE_RSS_SCHEDULER": "1",
        "XUNTU_WEB_DIST": str(args.dist.resolve()),
    }
    server = subprocess.Popen(
        [
            *uv,
            "uvicorn",
            "xuntu.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=ROOT,
        env=env,
    )
    errors: list[str] = []
    try:
        for _ in range(120):
            try:
                call(base, "/api/papers")
                break
            except OSError:
                time.sleep(0.5)
        else:
            raise RuntimeError("backend did not start")
        web_id = call(
            base,
            "/api/web/import-content",
            {"content": ARTICLE, "format": "markdown", "title": "Synthetic web article"},
        )["id"]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=not args.headed)
            page = browser.new_page(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
            page.set_default_timeout(8000)
            page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))
            page.on(
                "console",
                lambda msg: (
                    errors.append(f"console: {msg.text}")
                    if msg.type == "error" and "Failed to load resource" not in msg.text
                    else None
                ),
            )
            page.on(
                "response",
                lambda res: (
                    errors.append(f"http {res.status} {res.url.replace(base, '')}")
                    if res.status >= 400
                    else None
                ),
            )
            rec = Recorder(page, out)
            drive_pdf(page, rec, base, pdf_id)
            drive_web(page, rec, base, web_id)
            browser.close()
    finally:
        if sys.platform == "win32":  # venv launchers re-spawn the interpreter; kill the tree
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(server.pid)], capture_output=True)
        else:
            server.terminate()
        server.wait(timeout=20)

    # errors.txt is part of the before/after comparison: the fixture has no machine-text
    # layer, so one 404 is expected, and it must stay exactly one.
    (out / "errors.txt").write_text("\n".join(errors + rec.failures) + "\n", encoding="utf-8")
    for line in errors + rec.failures:
        print("NOTE", line)
    print(f"{rec.count} checkpoints written to {out}")
    return 1 if rec.failures or any(not e.startswith("http ") for e in errors) else 0


if __name__ == "__main__":
    sys.exit(main())
