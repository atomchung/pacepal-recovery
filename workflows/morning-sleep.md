# Check the morning card when Wrist Bridge asks

Use the configured PacePal checkout, timezone, private context, Garmin credentials, and Wrist Bridge pairing. Start here on a `morning_awaiting_sleep` webhook event. Bridge sends it while today has no morning card: on the user's first wrist raise of the morning, on a long-press refresh, or at a recheck time that the previous run reported. The event carries no health data and does not prove that last night's sleep reached Garmin. For a Git-backed routine, update the release checkout as described in SKILL.md before opening this workflow.

Run `python3 scripts/brief.py morning --post` with the options of the user's morning job, such as `--plan`.

- Exit 10 with `awaiting_sleep`: last night's sleep is not in Garmin yet. `brief.py` already told Wrist Bridge when to check again. End the run quietly.
- Exit 11 or `status=published`: today's morning card exists, the day is on hold, or the wait ended at local 18:00 (`sleep_missing`). End the run quietly.
- `awaiting_agent`: no morning card exists yet and the evidence is ready. Follow the morning publishing sequence in SKILL.md, including **Morning card waits for sleep** for `today_activities`. Confirm `bridge.action=set_card` and the version.

A webhook run does not notify the user. Keep the result off chat unless the user is already in the conversation.
