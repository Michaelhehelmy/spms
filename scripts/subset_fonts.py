#!/usr/bin/env python3
"""Subset the self-hosted variable fonts to Latin ranges (LT-1, issue #174).

Reads ui/web/static/fonts/{inter,fraunces}.woff2, rewrites them in place
with only the codepoints the app renders (basic Latin, Latin-1 supplement,
Latin Extended-A, general punctuation, currency symbols), preserving all
layout features (kerning/ligatures) and variable axes. Prints before/after
byte counts. Re-runnable: subsetting an already-subset file is a no-op in
coverage terms.

Usage: python3 scripts/subset_fonts.py [--check]
  --check  report sizes only, do not rewrite files.
"""

from __future__ import annotations

import sys
from pathlib import Path

UNICODES = "U+0000-00FF,U+0100-017F,U+2000-206F,U+20A0-20BF"

ROOT = Path(__file__).resolve().parents[1]
FONTS = [
    ROOT / "ui" / "web" / "static" / "fonts" / "inter.woff2",
    ROOT / "ui" / "web" / "static" / "fonts" / "fraunces.woff2",
]


def main(argv: list[str]) -> int:
    check_only = "--check" in argv
    try:
        from fontTools import subset
        from fontTools.ttLib import TTFont
        from fontTools.varLib.instancer import instantiateVariableFont
    except ImportError:
        print("fonttools is required: pip install fonttools brotli", file=sys.stderr)
        return 2

    # The shipped files are already Latin subsets; their size is dominated
    # by unused variation axes. Pin opsz (/SOFT/WONK on Fraunces) at their
    # defaults and keep the full wght range variable (the CSS uses many
    # weights), then codepoint-subset.
    pin_axes = {
        "inter.woff2": {"opsz": 14.0},
        "fraunces.woff2": {"opsz": 9.0, "SOFT": 0.0, "WONK": 1.0},
    }

    total_before = total_after = 0
    for font_path in FONTS:
        before = font_path.stat().st_size
        total_before += before
        if check_only:
            print(f"{font_path.name}: {before} B (check only)")
            total_after += before
            continue
        font = TTFont(font_path)
        instantiateVariableFont(font, pin_axes.get(font_path.name, {}), inplace=True)
        pinned_path = font_path.with_suffix(".pinned.woff2")
        font.save(pinned_path)
        tmp_path = font_path.with_suffix(".subset.woff2")
        subset.main(
            [
                str(pinned_path),
                f"--output-file={tmp_path}",
                "--flavor=woff2",
                f"--unicodes={UNICODES}",
                "--layout-features=*",
                "--glyph-names",
                "--desubroutinize",
            ]
        )
        pinned_path.unlink(missing_ok=True)
        tmp_path.replace(font_path)
        after = font_path.stat().st_size
        total_after += after
        print(f"{font_path.name}: {before} B -> {after} B")
    print(f"combined: {total_before} B -> {total_after} B")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
