# Check the morning card when Wrist Bridge asks

Use the configured PacePal checkout, timezone, private context, Garmin credentials, and Wrist Bridge pairing. Start here on a `morning_awaiting_sleep` webhook event. Bridge sends it while today has no morning card: on the user's first wrist raise of the morning, when the user looks at the watch again, on a long-press refresh, at a recheck time that the previous run reported, and once more at local 18:00 when the wait ends. The 18:00 wake is outside Bridge's daily wake cap. The event carries no health data and does not prove that last night's sleep reached Garmin. For a Git-backed routine, update the release checkout as described in SKILL.md before opening this workflow.

Run `python3 scripts/brief.py morning --post` with the options of the user's morning job, such as `--plan`. Add `--host-jobs FILE` with the host's current job rows (the JSON that `services status --jobs` reads) when you can list them: while the card waits, `brief.py` then tells Wrist Bridge when the next scheduled watch morning run starts, if that is before 18:00. Without a listing it sends no time; never estimate one.

- Exit 10 with `awaiting_sleep`: last night's sleep is not in Garmin yet. `brief.py` already told Wrist Bridge when to check again. End the run quietly.
- `awaiting_agent`: no morning card exists yet and the evidence is ready. Follow the morning publishing sequence in SKILL.md, including **Morning card waits for sleep** for `today_activities`. Confirm `bridge.action=set_card` and the version, then continue with **Bedtime card** below.
- `status=published`: today's morning card already exists. Continue with **Bedtime card** below.
- Exit 11 with `sleep_missing`: the morning window closed 5 minutes before local 18:00, so there is no morning card today, even if the sleep arrived late. The 18:00 wake normally ends this way. Continue with **Bedtime card** below.
- Any other exit 11, such as `already_sent` on a completed or held day: end the run quietly.

## Bedtime card

A host bedtime job that runs while a usual wearer's sleep is missing, before 17:55 local, exits 10. This step publishes that bedtime card once the sleep arrives or the wait ends. Skip it unless you can confirm that the user has an enabled watch bedtime job (see **Check enabled services** in SKILL.md).

Run `python3 scripts/brief.py bedtime --post` with the options of that job, such as `--wake`, `--buffer` and `--lead`, and without `--force`. After `sleep_missing`, `brief.py` sizes tonight from today's sleep if it has arrived, and otherwise from the usual sleep need and wake time with `sleep_basis: "usual"`; the card carries no note about it.

- `bridge.action=set_card` with a positive version: the bedtime card is published. End the run quietly.
- Exit 10, or exit 11 such as `already_sent`: end the run quietly.
- Any other exit: follow the exit-code table in SKILL.md.

A webhook run does not notify the user. Keep the result off chat unless the user is already in the conversation.
