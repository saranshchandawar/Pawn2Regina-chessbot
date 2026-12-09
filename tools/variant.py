#!/usr/bin/env python3
"""
Make a copy of a bot with some top-level constants changed, for A/B matches.

  python tools/variant.py my_bot/bot.py versions/cand.py USE_PVS=True CONTEMPT=10

Each NAME=VALUE replaces the line `NAME = ...` (top level, start of line) in the copy.
Fails if a name is not found, so a typo never silently tests the unchanged bot.
"""

import re
import sys
from pathlib import Path


def main():
    src, dst, *assigns = sys.argv[1:]
    text = Path(src).read_text(encoding="utf-8")
    for a in assigns:
        name, value = a.split("=", 1)
        pattern = re.compile(rf"^{re.escape(name)} = [^\n#]*?(\s*#.*)?$", re.M)
        text, n = pattern.subn(lambda m: f"{name} = {value}" + (m.group(1) or ""), text, count=1)
        if n != 1:
            sys.exit(f"constant {name} not found in {src}")
    Path(dst).write_text(text, encoding="utf-8")
    print(f"wrote {dst}: {' '.join(assigns)}")


if __name__ == "__main__":
    main()
