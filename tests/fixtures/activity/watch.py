#!/usr/bin/env python3
"""Controlled Local menu source. The socket argument names a test control file."""

from pathlib import Path
import sys
import time


def main(argv):
    if len(argv) != 4 or not argv[0].startswith("--socket=/") or argv[1:] != ["agent", "watch", "--json"]:
        return 2
    control = Path(argv[0].split("=", 1)[1])
    root = Path(__file__).parent
    frames = {p.stem: p for p in root.glob("*.json") if p.name != "cases.json"}
    frames["mismatch"] = root / "invalid" / "old-version.json"
    while True:
        name = control.read_text(encoding="utf-8").strip()
        if name in frames:
            sys.stdout.buffer.write(frames[name].read_bytes())
            sys.stdout.buffer.flush()
        elif name not in ("silent", ""):
            return 1
        time.sleep(1)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, UnicodeError):
        sys.exit(1)
