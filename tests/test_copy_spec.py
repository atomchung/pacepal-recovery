"""The limits table in COPY_AND_TYPOGRAPHY_SPEC.md must match bridge/contracts/limits.json."""
import importlib.util
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "COPY_AND_TYPOGRAPHY_SPEC.md"
LIMITS = json.loads((ROOT / "bridge" / "contracts" / "limits.json").read_text(encoding="utf-8"))

_spec = importlib.util.spec_from_file_location("brief", ROOT / "scripts" / "brief.py")
brief = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(brief)


def spec_states():
    """Return {state: [tones]} from the state table of section 3.2 (tones in the order the spec lists them)."""
    section = SPEC.read_text(encoding="utf-8").split("### 3.2", 1)[1].split("補充系統卡片範例", 1)[0]
    header, states = None, {}
    for line in section.splitlines():
        if not line.startswith("|") or set(line) <= set("|- "):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if header is None:
            header = cells
            continue
        state = re.fullmatch(r"`(\w+)`", cells[0]).group(1)
        states[state] = re.findall(r"`(\w+)`", cells[1])
    return header, states


# Row label in the spec table -> value in limits.json.
ROWS = {
    "`headline`": LIMITS["max_lengths"]["headline"],
    "`sub`": LIMITS["max_lengths"]["sub"],
    "`plan`（選填）": LIMITS["max_lengths"]["plan"],
    "`detail`": LIMITS["max_lengths"]["detail"],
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


class StateTableTests(unittest.TestCase):
    def test_states_and_tones_match_the_contract(self):
        _, states = spec_states()
        self.assertEqual(set(states), set(LIMITS["states"]))
        for state, tones in states.items():
            with self.subTest(state=state):
                self.assertEqual(tones[0], LIMITS["default_tone_by_state"][state])
                self.assertTrue(set(tones) <= set(LIMITS["tones"]))

    def test_table_has_no_exit_or_notification_columns(self):
        header, _ = spec_states()
        self.assertEqual(header[:2], ["`state`", "預設 `tone`"])
        self.assertFalse([cell for cell in header if "decay" in cell or "通知" in cell])

    def test_contract_has_no_per_state_exit_that_differs_or_notification_states(self):
        self.assertEqual(set(LIMITS["default_decay_by_state"].values()), {"seen"})
        self.assertNotIn("notify_states", LIMITS)

    def test_assistant_cards_use_the_states_and_tones_the_spec_lists(self):
        _, states = spec_states()
        for state_arg, score in (("push", None), ("easy", None), ("rest", None), (None, 90), (None, 50), (None, 10)):
            state, tone = brief.resolve_morning_card_style(state_arg, score)
            self.assertIn(tone, states[state])
        card = brief.build_activity_card({"date": "2026-01-10", "activity": {"type": "running", "minutes": 45}})
        self.assertIn(card["tone"], states[card["state"]])
        self.assertEqual((card["state"], card["tone"]), ("payoff", "payoff"))
        self.assertIn("`payoff` / `payoff` — `WORKOUT DONE`", SPEC.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
