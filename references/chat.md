# Chat replies

Read this for a `morning_chat`, `activity_chat`, `bedtime_chat`, `pairing_replaced` or `job_blocked` task, a
bedtime question, or journal answers. Write chat messages in the shape from SKILL.md's "Replying in
chat". A `morning_chat` task that carries `weekly_review` or `journal_ask` adds them after the reading,
as [journal.md](journal.md) describes.

**Distances and paces.** Write them in the unit the user speaks, else as the `units` of the evidence
says, else in kilometres.

**Submitting a chat task.** Write the message from the task's `evidence`. Submit `delivered` as the
task's `input` describes: in a job run once the host confirms it sent the message; in a
conversation, where your final reply is the only way to the user, with the message itself. Submit
`skip` when nothing goes to the user. Either way the item is not offered again today.

**A fact to check.** A fact in `private_context` marked `review: true` has had no end date for a
week. Put its `question` at the end of the message, before any weekly review or daily questions,
in the language of the conversation. Submitting `delivered` records the question (a `--preview`
records it when it hands the fact over), so it is never asked again; with no answer a fact simply
expires.

## Another assistant took over the watch

A `pairing_replaced` task comes from a scheduled run: since `evidence.replaced_on` the watch is
paired with `evidence.assistant`, so no card reaches it from here. Tell the user once, in their
language and plain words, and let them choose: stop PacePal here, or pair this assistant again,
which takes the watch back. Change nothing until they answer; submit `delivered` once the message
is sent. If they stop, run `teardown --all` and delete its host jobs; if they pair again, `pair`.

## A scheduled run is blocked

A `job_blocked` task comes from a scheduled run that stopped on something only the user can fix: no
card reaches the watch until then. By `evidence.reason`:

- `garmin_key_rejected`: Garmin no longer accepts the Personal API key, for example after the user
  deleted or recreated it. The user creates a new key and saves it as the `onboarding` steps say.
- `garmin_key_missing`: this machine has no Garmin key. The same steps fix it.
- `token_missing`: this machine lost the watch pairing. Pair again with `pair`.

Tell the user once, in their language and plain words, what stopped and the step that fixes it;
submit `delivered` once the message is sent.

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

`brief.py` sizes the time again in the evening run and after a workout, and replaces the card on the
watch when the in-bed time moves by 15 minutes or more. It takes the wake time from the first source
that has one, named in `wake_source`:

1. `tonight_override`: a time the user gave for tonight only.
2. `user`: the time the user gave at setup.
3. `garmin_sleep_schedule`: the time set in Garmin Connect.
4. `usual_wake`: the median of the last 14 nights, for the same kind of day (weekday or weekend).
5. `garmin_optimal_window`: Garmin's suggested sleep window.

When the user says when they wake tomorrow, run `python3 scripts/brief.py bedtime --channel watch
--wake HH:MM` (`--channel chat` in chat); it keeps that time for this night only and sizes the card
again. The time follows `need_source` (a need far below the recent median is replaced by the
median) and stops 60 minutes before the usual sleep start: `shortfall_minutes` is the sleep that
leaves out, made up the next night. A card sized after its in-bed time says to go to bed now. The
rules are in the product spec, section 6.

## Journal answers

When the user's message is journal answers, confirm what was recorded, for which day (yesterday, or
the date a late reply was for), and what is still unknown.
Add a reading only if they ask. The journal itself is in [journal.md](journal.md).
