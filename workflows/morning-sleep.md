# Update the morning card when last night's sleep arrives

Use the configured PacePal checkout, timezone, private context, Garmin credentials, and Wrist Bridge pairing. Start here on a `morning_awaiting_sleep` webhook event or a scheduled morning run. The event means only that the watch synced while today's morning card awaits last night's sleep; it carries no health data and does not prove that sleep reached Garmin. For a Git-backed routine, update the release checkout as described in SKILL.md before opening this workflow.

Run `python3 scripts/brief.py morning --post` with the options of the user's morning job, such as `--plan`.

- Exit 10 with `awaiting_sleep`: sleep has not reached Garmin. End the run quietly. The next wake or scheduled run checks again until local 12:00.
- `status=published` or exit 11: today's card is final: it was already updated, it never awaited sleep, or the wait ended at 12:00. End quietly.
- `awaiting_agent` with `sleep_update`: sleep arrived. Read private context and relevant journal entries, then re-assess today with all evidence. Write one sentence within `sleep_update.coach_detail_max_chars` and publish it with `morning --post --coach-detail TEXT`, adding `--recovery-score`, `--target-load` or `--coach-plan` only as in SKILL.md. Publish even when the recommendation is unchanged. If it differs from `sleep_update.previous_card`, say why in TEXT. `brief.py` puts `card_note` (sleep added) before TEXT. Confirm `bridge.action=set_card`, `bridge.sleep_update=true` and the version.
- `awaiting_agent` without `sleep_update`: no morning card exists yet today. Follow the morning publishing sequence in SKILL.md.

This is the one morning update. Later runs return `published`. Keep the update off chat unless the user is already in the conversation; a webhook or scheduled run does not notify the user.
