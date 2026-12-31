#!/usr/bin/env python3
"""
Builds app/laya-desk.html, the dashboard as one self-contained page (nothing to load from the internet), from:

  app/src/page.html     the markup
  app/src/desk.css      the styles and the dark / light themes
  app/src/*.js          the scripts, joined in the order of their number (they share one scope)
  app/fonts/*.woff2     the fonts, embedded
  app/example-data.json the practice day shown when no bridge is connected

  python3 app/build_desk.py            build
  python3 app/build_desk.py --check    exit 1 if laya-desk.html is not what the sources give (the tests run this)
"""
import base64
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC, FONTS = HERE / "src", HERE / "fonts"
FACES = [("Barlow Semi Condensed", "500", "BarlowSemiCondensed-500"), ("Barlow Semi Condensed", "600", "BarlowSemiCondensed-600"),
         ("Barlow Semi Condensed", "700", "BarlowSemiCondensed-700"), ("IBM Plex Mono", "400", "IBMPlexMono-400"),
         ("IBM Plex Mono", "500", "IBMPlexMono-500"), ("IBM Plex Mono", "600", "IBMPlexMono-600"),
         ("IBM Plex Sans", "400 600", "IBMPlexSans-var")]


def build() -> str:
    faces = "\n".join(
        '@font-face { font-family: "%s"; font-weight: %s; font-display: swap; src: url(data:font/woff2;base64,%s) format("woff2") }'
        % (family, weight, base64.b64encode((FONTS / (name + ".woff2")).read_bytes()).decode())
        for family, weight, name in FACES)
    data = json.dumps(json.loads((HERE / "example-data.json").read_text()), separators=(",", ":")).replace("<", "\\u003c")
    js = "\n".join(f.read_text() for f in sorted(SRC.glob("*.js")))
    if "</script" in js.lower():
        raise SystemExit("a script contains </script: it would end the page's script block early")
    page = (SRC / "page.html").read_text()
    for mark, text in (("/*__FONTS__*/", faces), ("/*__CSS__*/", (SRC / "desk.css").read_text()), ("__EXAMPLE_DATA__", data), ("/*__JS__*/", js)):
        if page.count(mark) != 1:
            raise SystemExit(f"page.html must contain {mark} once")
        page = page.replace(mark, text)
    return page


def main() -> int:
    out, html = HERE / "laya-desk.html", build()
    if "--check" in sys.argv[1:]:
        same = out.exists() and out.read_text() == html
        print("laya-desk.html is up to date" if same else "laya-desk.html is NOT up to date: run python3 app/build_desk.py")
        return 0 if same else 1
    out.write_text(html)
    print("wrote laya-desk.html", len(html), "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
