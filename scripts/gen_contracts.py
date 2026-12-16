"""Generate Pydantic models from specs/openapi.yaml into backend/src/advisor/contracts/rest.py.

    python scripts/gen_contracts.py           # regenerate
    python scripts/gen_contracts.py --check   # fail if the committed file differs (CI drift check)
"""

from __future__ import annotations

import argparse
import difflib
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "specs" / "openapi.yaml"
OUT = ROOT / "backend" / "src" / "advisor" / "contracts" / "rest.py"

ARGS = [
    "--input-file-type", "openapi",
    "--output-model-type", "pydantic_v2.BaseModel",
    "--target-python-version", "3.12",
    "--use-standard-collections",
    "--use-union-operator",
    "--use-schema-description",
    "--field-constraints",
    "--use-double-quotes",
    "--enum-field-as-literal", "one",
    "--disable-timestamp",
    "--snake-case-field",
    "--formatters", "black", "isort",
    "--allow-population-by-field-name",
]


def generate(target: Path) -> None:
    cmd = [sys.executable, "-m", "datamodel_code_generator", "--input", str(SPEC), "--output", str(target), *ARGS]
    subprocess.run(cmd, check=True)  # noqa: S603 - fixed argv, no shell
    # Always LF, whatever the OS: the file is compared byte-for-byte in CI (.gitattributes keeps LF too).
    target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n"))


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n").splitlines(keepends=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    opts = parser.parse_args()
    if not opts.check:
        generate(OUT)
        print(f"wrote {OUT.relative_to(ROOT)}")
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        fresh = Path(tmp) / "rest.py"
        generate(fresh)
        new = _lines(fresh)
    old = _lines(OUT) if OUT.exists() else []
    if new == old:
        print("contracts up to date")
        return 0
    sys.stdout.writelines(difflib.unified_diff(old, new, "committed", "generated", n=1))
    print("\ncontracts are out of date: run python scripts/gen_contracts.py", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
