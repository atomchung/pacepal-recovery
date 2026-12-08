# Check the morning card when Wrist Bridge asks

Use the configured PacePal checkout, timezone, private context, Garmin credentials, and Wrist Bridge pairing. Start here on a `morning_awaiting_sleep` webhook event. Bridge sends it while today has no morning card: on the user's first wrist raise of the morning, when the user looks at the watch again, on a long-press refresh, at a recheck time that the previous run reported, and once more at local 18:00 when the wait ends. The 18:00 wake is outside Bridge's daily wake cap. The event carries no health data and does not prove that last night's sleep reached Garmin. For a Git-backed routine, update the release checkout as described in SKILL.md before opening this workflow.

Run `python3 scripts/brief.py run webhook --reason morning_awaiting_sleep`. Add `--host-jobs FILE` with the host's current job rows (the JSON that `services status --jobs` reads) when you can list them: while the card waits, `brief.py` then tells Wrist Bridge when the next scheduled watch morning run starts, if that is before 18:00. Without a listing it sends no time; never estimate one. Handle the result as in **Scheduled and webhook runs** in SKILL.md:

- `status: done`: nothing is left for you. If last night's sleep is still missing, `brief.py` already told Wrist Bridge when to check again. If today's morning card already existed, or the morning window closed 5 minutes before local 18:00 (`sleep_missing`, how the 18:00 wake normally ends), `brief.py` also published the bedtime card that was waiting. There is no morning card on a `sleep_missing` day, even if the sleep arrived late. End the run quietly.
- `status: needs_agent` with a `morning_card` task: no morning card exists yet and the evidence is ready. Follow the morning publishing sequence in SKILL.md, including **Morning card waits for sleep** for `today_activities`. Confirm `bridge.action=set_card` and the version, then run the task's `follow_up` once to publish the waiting bedtime card.
- Any non-zero exit: follow the exit-code table in SKILL.md.

A webhook run does not notify the user. Keep the result off chat unless the user is already in the conversation.
