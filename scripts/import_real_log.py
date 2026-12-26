"""Import one public log locally without generating labels or predictions."""

import argparse
import json
import re
from pathlib import Path

from devops_copilot import diagnose, redact

DESTINATION = Path(__file__).resolve().parents[1] / "eval/failures/real"
LIMIT = 10 * 1024 * 1024


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("case_id")
    parser.add_argument("--output", type=Path, default=DESTINATION)
    args = parser.parse_args()
    if not re.fullmatch("[a-z0-9][a-z0-9_-]{0,79}", args.case_id):
        parser.error("use a lowercase case ID containing letters, digits, underscores or hyphens")
    path = args.log
    if (
        path.suffix.lower() not in {".log", ".txt"}
        or path.name.startswith(".")
        or path.is_symlink()
        or not path.is_file()
    ):
        parser.error("provide a regular public .log or .txt file")
    try:
        with path.open("rb") as source:
            raw = source.read(LIMIT + 1)
        if len(raw) > LIMIT or b"\0" in raw:
            parser.error("expected a text log up to 10 MiB")
        text = diagnose.normalize(raw.decode("utf-8-sig"))
        if not text.strip():
            parser.error("empty log")
        clean, counts = redact.redact(text)
        record = {"id": args.case_id, "log": clean, "expected_cause": ""}
        args.output.mkdir(parents=True, exist_ok=True)
        target = args.output / f"{args.case_id}.json"
        with target.open("x", encoding="utf-8", newline="\n") as out:
            out.write(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    except FileExistsError:
        parser.error("case already exists; use a new ID")
    except (OSError, UnicodeError):
        parser.error("could not read UTF-8 input or save the case")
    print(f"Imported {args.case_id} with {sum(counts.values())} redactions. Review before sharing.")


if __name__ == "__main__":
    main()
