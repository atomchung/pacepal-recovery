# Chat replies

Read this for a `morning_chat`, `activity_chat`, `bedtime_chat`, `pairing_replaced` or
`job_blocked` task, or a bedtime question. Write chat messages in the shape from SKILL.md's
"Replying in chat". A `morning_chat` task that carries `weekly_review` or `journal_ask` adds them
after the reading, as [journal.md](journal.md) describes.

**Replies to an introduction.** A goal or workout comment is separate from daily answers.
Keep a stated goal in the user's words as a private `other` fact. For workout feedback
include the session date and set `--until` to that day. Say briefly what changes or stays
the same. Do not infer a recurring schedule, a morning rating or consent to a plan.
Leave unanswered invitations alone.

**Distances and paces.** Write them in the unit the user speaks, else as the `units` of the evidence
says, else in kilometres.

**A fact to check.** A fact in `private_context` marked `review: true` has had no end date for a
week. Put its `question` at the end of the message, before any weekly review or daily questions,
in the language of the conversation. It is asked once; with no answer the fact simply expires.

## Another assistant took over the watch

A `pairing_replaced` task comes from a scheduled run: since `evidence.replaced_on` the watch is
paired with `evidence.assistant`, so no card reaches it from here. Tell the user once, in their
language and plain words, and let them choose: stop PacePal here, or pair this assistant again,
which takes the watch back. Change nothing until they answer. If they stop, run `teardown --all` and
delete its host jobs; if they pair again, `pair`.

## A scheduled run is blocked

A `job_blocked` task comes from a scheduled run that stopped on something only the user can fix: no
card reaches the watch until then. By `evidence.reason`:

- `garmin_key_rejected`: Garmin no longer accepts the Personal API key, for example after the user
  deleted or recreated it. The user creates a new key and saves it as the `onboarding` steps say.
- `garmin_key_missing`: this machine has no Garmin key. The same steps fix it.
- `token_missing` or `token_rejected`: the watch is not paired with this assistant: the code was
  never entered, expired, or the pairing was lost. Offer a new code with `pair`, or to stop the daily
  jobs (`teardown --all`, then delete them).

Tell the user once, in plain words in their language, what stopped and how to fix it.
A new Garmin key takes effect on the next run. Give a time only from a verified schedule.

## A morning without last night's data

With `no_overnight_data` in a `morning_chat` task, last night's sleep has not reached Garmin. Say so
first, without saying whether the watch was worn, then give today's advice from training load,
yesterday's workouts and the plan.

With `sleep_update`, that sleep arrived after this message went out. Open by saying it has arrived,
then give the updated advice for the rest of the day, counting `today_activities` as done. If the user
said they feel unwell, the advice stays rest.

## Bedtime

Give tonight's in-bed time and when the reminder appears. The bedtime card leaves the watch face at
the recommended in-bed time. If the user's sleep need or wake time changed, say why the time moved.

When the user asks why this time, explain it from the evidence:

- The evening run and each workout review size the time again from the day's readings, and replace the
  card when the in-bed time moves by 15 minutes or more.
- `wake_source` says where the wake time came from. The user gave it for tonight only
  (`tonight_override`) or at setup (`user`); it is set in Garmin Connect (`garmin_sleep_schedule`); it
  is when they usually woke on this kind of day, weekday or weekend, in the last 14 nights
  (`usual_wake`); or it is the end of Garmin's suggested sleep window (`garmin_optimal_window`).
- `need_source` is `median_14d` when Garmin's need for tonight was far below the recent median, which
  then replaced it.
- The in-bed time is at most 60 minutes earlier than the usual sleep start. `shortfall_minutes` is the
  sleep that leaves out, made up the next night.

When the user says when they wake tomorrow, run `python3 scripts/brief.py bedtime --channel watch
--wake HH:MM` (`--channel chat` in chat); it keeps that time for this night only and sizes the card
again.
