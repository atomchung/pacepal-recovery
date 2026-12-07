"""The limits table in COPY_AND_TYPOGRAPHY_SPEC.md must match bridge/contracts/limits.json."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "COPY_AND_TYPOGRAPHY_SPEC.md"
LIMITS = json.loads((ROOT / "bridge" / "contracts" / "limits.json").read_text(encoding="utf-8"))

# Row label in the spec table -> value in limits.json.
ROWS = {
    "`headline`": LIMITS["max_lengths"]["headline"],
    "`sub`": LIMITS["max_lengths"]["sub"],
    "`plan`（選填）": LIMITS["max_lengths"]["plan"],
    "`detail`": LIMITS["max_lengths"]["detail"],
    "`notify.title`": LIMITS["max_lengths"]["notify_title"],
    "`notify.sub`": LIMITS["max_lengths"]["notify_sub"],
    "`notify.body`": LIMITS["max_lengths"]["notify_body"],
    "`checkin.reason`": LIMITS["max_lengths"]["checkin_reason"],
    "整包同步回應 JSON": LIMITS["max_sync_response_bytes"],
}


def spec_limits():
    """Return {row label: first bold number} from the spec's limits table."""
    section = SPEC.read_text(encoding="utf-8").split("## 4.", 1)[1]
    rows = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) >= 2 and cells[0] in ROWS:
            rows[cells[0]] = int(re.search(r"\*\*([\d,]+)", cells[1]).group(1).replace(",", ""))
    return rows


class CopySpecTests(unittest.TestCase):
    def test_limits_table_matches_contract(self):
        found = spec_limits()
        self.assertEqual(set(found), set(ROWS), "limits table rows missing from the spec")
        for label, value in ROWS.items():
            with self.subTest(row=label):
                self.assertEqual(found[label], value)

    def test_card_ttl_matches_contract(self):
        text = SPEC.read_text(encoding="utf-8")
        hours = LIMITS["max_card_ttl_seconds"] // 3600
        self.assertIn(f"**{hours} 小時（{LIMITS['max_card_ttl_seconds']:,} 秒）**", text)


if __name__ == "__main__":
    unittest.main()
