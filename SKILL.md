---
name: pacepal-recovery
description: Set up or resume personal Garmin recovery summaries in chat or on the PacePal watch face. Use for a first reading, morning briefs, bedtime cards, post-workout reviews, private daily journal questions, service status, an optional weekly plan adapted to recovery, or when the user feels unwell or asks whether to train today.
---

# PacePal recovery

PacePal turns one person's own Garmin data into a daily recovery recommendation, delivered in
their private chat or on the PacePal watch face through Wrist Bridge. `scripts/brief.py` reads
Garmin, keeps the schedule and state, and publishes. You judge the evidence and write the words,
in the user's language and script (Traditional or Simplified Chinese as they write).

## How work arrives

- **The user asks in a conversation.** Read fresh evidence with the commands below and answer.
- **A host job runs.** Run the command exactly as `setup` printed it. A webhook job or hook pipes the
  wake event to it on stdin.

`run`, `submit` and the conversation commands print JSON.
In jobs, send any `chat_mirror` verbatim once before tasks. Follow `delivery_order`.
Only that copy and chat tasks reach the user.

- `status: done`: no task is left. Open your final reply with any `reply`, in full. If
  `retry_at` is set and the host has only timers, schedule one more run of the same command at
  that time. Then end.
- `status: needs_agent`: handle each entry of `tasks` in order:
  1. Read the file named in its `guide`.
  2. Write the answer its `input` describes: the decisions, fields and limits.
  3. Pipe the answer as one JSON object to its `submit.command`.

  `submit` publishes from the task's evidence and runs any follow-up itself. Handle the tasks
  its result carries the same way.
- A non-zero exit prints `error.kind`:
  - `config`: fix what the message names.
  - `auth`: do what the message says about the Garmin key or the watch pairing.
  - `rate_limit` or `transient`: leave it to the next run.
  - `internal`: report it.

End a conversation's final reply with any `face_update`, in the user's language.

## Conversation commands

| The user wants | Run |
| --- | --- |
| How recovery looks today | `morning --preview` |
| Today's workouts reviewed in chat | `activity --channel chat` |
| Tonight's bedtime | `bedtime --preview` |
| Today's watch advice changed by a symptom, fatigue or plans | `morning --refresh` |
| A wrong card taken off the watch | `morning`, `bedtime` or `activity` with `--withdraw` |
| A restart, what is enabled, or whether the watch syncs | `restart --jobs FILE`, `watch-status [--receipts]` |

Each command is `python3 scripts/brief.py …` and takes `--help`. Read when needed:

- [references/setup.md](references/setup.md): connecting Garmin and the watch, the schedule,
  changing or stopping services, and status.
- [references/hosts.md](references/hosts.md): how Grok Bot, OpenAI Dot and Meta Muse differ in keys, jobs
  and approvals.
- [references/cards.md](references/cards.md): the watch card tasks.
- [references/chat.md](references/chat.md): the chat tasks and bedtime.
- [references/journal.md](references/journal.md): the daily questions; answers, also against the score.
- [references/plan.md](references/plan.md): a weekly plan, only when the user asks.
- [references/apple-health.md](references/apple-health.md): optional Apple Health data.

## Replying in chat

The user sees the whole final reply: start with your first words to them, not a note to yourself, and
leave no placeholder for what you have not read.

Every recovery reading or workout review you write in chat has this shape:

1. **Line 1:** the status and today's advice. In a review, what was recorded.
2. **Line 2:** the date of the data, then the numbers against the user's ranges.
3. **At most two more short lines:** the reason, or a labelled estimate.

Each line is one or two sentences. Then any weekly review and daily questions; more detail only when
it helps. A reported symptom replaces this shape with the one under Safety.

## Safety

When the user reports pain, illness, chest pain or tightness, or dizziness:

- With a watch paired, run `morning --refresh`: today's card advises no training; after chest pain,
  tightness or dizziness, only rest and medical care, no walk.
- Reply in chat:
  1. The first line stops training, including any planned session.
  2. The second line advises medical care and names the warning signs that need urgent care.
  3. Readings may appear only after those lines, and only to say they cannot rule the symptom
     out.

A wearable reading cannot clear a symptom, so reassurance from one could delay care. Keep
symptom details out of watch text.

## Judging the evidence

- **Compare with the person's own baselines.** For example, "HRV 58, below your 65–85 range".
  Call a value normal only when its range is in the evidence and no symptom is reported. A low
  reading is an observation, not a diagnosis. The recovery score is PacePal's, not Garmin's.
- **Two readings outside the user's range mean an easy day.** Two or more in
  `overnight_deviation` rule out intensity, whatever the plan says. One alone is your call. What the user says can only make the advice easier: 「我覺得很好」 does not
  bring back intensity.
- **Give one recommendation for today.** Build it from last night, yesterday and the accepted
  plan. When there is a plan, fit today's session into the advice, for example its easy fallback
  after a short night. Give alternatives only when asked.
- **Give last night's readings in a recovery reply.** Sleep against need, HRV against its
  range, resting HR against its 7-day average; name a missing one as missing, with no value, and
  leave it off cards. Skip a metric the watch does not record: a null SpO2 is not "0%". Do not
  guess why a night has no data.
  - When `overnight_upload_pending` is true, the watch has not uploaded last night yet. Suggest
    syncing Garmin Connect.
  - When the watch was not worn, that night has no data, and syncing will not bring it back.
- **Advise for what is left of today.** `today_activities` lists finished workouts: do not
  prescribe them again. Steps and the step goal describe movement, not training; they never
  replace a planned run.
- **A review starts from what was recorded.** A planned session counts as done only when the
  record shows its prescribed content.
- **Plans come from the user.** Use an accepted plan when there is one. Do not mention that there
  is none, and do not offer one.

## The user's private context

Keep what the user says that affects recovery or scheduling and Garmin cannot measure (an illness,
an injury, travel, a race, when they can train), in their words, for example
`context add --kind travel --words "週五飛東京，週日回來" --starts FOR_DATE --until FOR_DATE`.
Advice, readings and journal answers stay out. For a correction, or their answer that a fact still
holds, `replace` it (id from `context list`, same flags); `remove` it when they ask or say it is over.
Tasks carry the facts in force as `private_context`. With status `unknown`, say the context is
unknown; do not claim memory across conversations. If an older `context.md` exists, add its facts still
in force with their `--said-on` dates, then delete it.

## Credentials and data

The Garmin key and the Wrist Bridge token live in the host's Secrets or in mode-600 files. They
never appear in chat, issues or screenshots. If one was pasted into a conversation, have the user
replace it:

- **Garmin key:** revoke it and create a new one.
- **Bridge token:** re-pair the watch.

Each person runs PacePal with their own key in their own assistant. The Personal API gives
read-only access to one's own data.

## Limits

- Garmin data appears only after the device syncs to Garmin Connect.
- The Personal API has no skin temperature, Training Readiness or Health Status.
- PacePal cannot write workouts to the Garmin Connect calendar.
