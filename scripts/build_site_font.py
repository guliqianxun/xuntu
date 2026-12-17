"""Subset Noto Serif SC to the characters the website sets in it.

Run again after changing a heading on the site:
    uv run --with fonttools --with brotli python scripts/build_site_font.py NotoSerifSC-VF.ttf
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

SITE = Path(__file__).resolve().parents[1] / "apps" / "site" / "public"

html = "".join(page.read_text(encoding="utf-8") for page in sorted(SITE.glob("*.html")))
used = "寻途译查留" + "".join(re.findall(r"<h[12][^>]*>(.*?)</h[12]>", html, re.S))
font = instantiateVariableFont(TTFont(sys.argv[1]), {"wght": 700})
subsetter = subset.Subsetter(subset.Options(flavor="woff2", layout_features=["*"]))
subsetter.populate(text=re.sub(r"<[^>]+>|\s", "", used))
subsetter.subset(font)
font.flavor = "woff2"
out = SITE / "fonts" / "xuntu-song.woff2"
font.save(out)
print(f"{out} {out.stat().st_size} bytes")
