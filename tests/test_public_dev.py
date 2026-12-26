import gzip
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "eval/failures/real/dev/cases.jsonl"


def test_public_dev_is_separate_and_sanitized():
    cases = [json.loads(line) for line in MANIFEST.read_text(encoding="utf8").splitlines()]
    assert len({c["id"] for c in cases}) >= 19
    assert sum(c["kind"] == "symptom" for c in cases) >= 3
    for case in cases:
        path = ROOT / case["log"]
        assert path.resolve().parent == MANIFEST.parent
        text = gzip.decompress(path.read_bytes()).decode("utf8")
        assert case["evidence"] in text
        assert not re.search(
            r"(?i)[?&](?:x-amz-(?:signature|credential|security-token)|hmac|akamai_signature|sig)=(?!\[REDACTED)", text
        )
