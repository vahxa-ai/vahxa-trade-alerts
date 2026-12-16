"""Turn pytest failures into GitHub Actions error annotations, so they show on the pull request and
can be read without opening the job log.

Usage: ci_annotate.py <pytest output file> [path prefix for test files]
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

SUMMARY = re.compile(r"^(FAILED|ERROR) (\S+?)(?:::(\S+))?(?: - (.*))?$")


def _escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "").replace("\n", "%0A")


def main() -> None:
    log = Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace").splitlines()
    prefix = sys.argv[2] if len(sys.argv) > 2 else ""
    found = 0
    for line in log:
        m = SUMMARY.match(line.strip())
        if m:
            kind, path, test, message = m.groups()
            title = f"{kind} {test or path}".replace(",", " ").replace("::", " ")
            print(f"::error file={prefix}{path},title={title}::{_escape(message or kind)}")
            found += 1
    tail = "\n".join(log[-80:])
    print(f"::error title=pytest output (last 80 lines)::{_escape(tail)}")
    print(f"{found} failure(s) annotated")


if __name__ == "__main__":
    main()
