"""Validate UTC runner timestamps without scoring or displaying log contents."""

import json
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{7}Z")


def validate(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        raise ValueError(f"Empty log: {path}")
    for number, line in enumerate(lines, 1):
        stamp, space, _ = line.partition(" ")
        if not space or not STAMP.fullmatch(stamp):
            raise ValueError(f"{path}:{number}: expected UTC with seven fractional digits")
        datetime.fromisoformat(stamp)


if __name__ == "__main__":
    manifest = ROOT / "eval/failures/cases.jsonl"
    scored = {ROOT / json.loads(row)["log"] for row in manifest.read_text(encoding="utf-8").splitlines()}
    review = set((ROOT / "tests/fixtures/review").glob("*.log"))
    if len(scored) != 58 or len(review) != 10 or scored & review:
        raise ValueError("Expected 58 scored logs and 10 separate review logs")
    for path in scored | review:
        validate(path)
    print("Valid timestamps in 58 scored and 10 review logs")
