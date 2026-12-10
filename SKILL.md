---
name: pacepal-recovery
description: Set up or resume personal Garmin recovery summaries in chat or on the PacePal watch face. Use for a first reading, morning briefs, bedtime cards, post-workout reviews, private daily journal questions, service status, or an optional weekly plan adapted to recovery.
---

# PacePal recovery

PacePal turns one person's own Garmin data into a daily recovery recommendation, delivered in
their private chat or on the PacePal watch face through Wrist Bridge. `scripts/brief.py` reads
Garmin, keeps the schedule and state, and publishes. You judge the evidence and write the words,
in the user's language and script (Traditional or Simplified Chinese as they write).

## How work arrives

- **The user asks in a conversation.** Read fresh evidence with the commands below and answer.
- **A host job runs.** Run the command exactly as `setup` printed it. A webhook job pipes the
  request body to it on stdin.

`run`, `submit` and the conversation commands print one JSON result (`schemas/run_result.schema.json`):

- `status: done`: nothing is left to write. If `retry_at` is set and the host has only timers,
  schedule one more run of the same command at that time. Then end.
- `status: needs_agent`: handle each entry of `tasks` in order:
  1. Read the file named in its `guide`.
  2. Write the answer that its `input` describes. `input` lists the decisions, the fields, and
     their limits.
  3. Pipe the answer as one JSON object to its `submit.command`.

  `submit` publishes from the evidence in the task and runs any follow-up itself. If its result
  carries more tasks, handle them the same way.
- A non-zero exit prints `error.kind`:
  - `config`: fix what the message names.
  - `auth`: the Garmin key or the watch pairing needs replacing.
  - `rate_limit` or `transient`: leave it to the next run.
  - `internal`: report it.

A scheduled or webhook run reaches the user only through a chat task's message. Everything else
stays in the host's run log.

## Conversation commands

| The user wants | Run |
| --- | --- |
| How recovery looks today | `morning --preview` |
| Today's workouts reviewed in chat | `activity --channel chat` |
| Tonight's bedtime | `bedtime --preview` |
| Today's watch advice revised after the chat changed the plan (a symptom, fatigue, schedule) | `morning --refresh` |
| A wrong card taken off the watch | `morning`, `bedtime` or `activity` with `--withdraw` |
| What is enabled, or whether the watch is syncing | `services status --jobs FILE`, `watch-status [--receipts]` |

Each command is `python3 scripts/brief.py …` and takes `--help`. Use these references when the
work needs them:

- [references/setup.md](references/setup.md): connecting Garmin and the watch, the schedule,
  changing or stopping services, and status questions.
- [references/cards.md](references/cards.md): the watch card tasks.
- [references/chat.md](references/chat.md): the chat tasks, bedtime and journal answers.
- [references/journal.md](references/journal.md): the private daily questions.
- [references/plan.md](references/plan.md): a weekly plan, only when the user asks for one.
- [references/hosts.md](references/hosts.md): steps that differ by host, such as the Garmin key on Meta Muse.

## Replying in chat

Every recovery reading or workout review you write in chat has this shape:

1. **Line 1:** the status and today's advice. In a review, what was recorded.
2. **Line 2:** the date of the data, then the numbers against the user's ranges.
3. **At most two more short lines:** the reason, or a labelled estimate.

Each line is one or two sentences. Add pending journal questions or more detail after these lines
only when they help. A reported symptom replaces this shape with the one under Safety.

## Safety

When the user reports pain, illness, chest pain or tightness, or dizziness:

- With a watch paired, run `morning --refresh`: today's advice becomes a day without training, such
  as「今天不練，輕鬆走走可以」.
- Reply in chat:
  1. The first line stops training, including any planned session.
  2. The second line advises medical care and names the warning signs that need urgent care.
  3. Readings may appear only after those lines, and only to say they cannot rule the symptom
     out.

A wearable reading cannot clear a symptom, so reassurance from one could delay care. Keep the
symptom's details out of watch text.

## Judging the evidence

- **Compare with the person's own baselines.** Compare each value with the user's own range,
  for example "HRV 58, below your 65–85 range". Call a value normal only when its range is in the
  evidence and no symptom is reported. A low reading is an observation, not a diagnosis. Label
  your recovery score as your estimate when you explain it.
- **Two readings outside the user's range mean an easy day.** `overnight_deviation` lists last
  night's readings outside the user's range. With two or more, advise no intensity, whatever the
  plan says, until they are back. One alone, often a short night, is your call. What the user says
  can only make the advice easier: 「我覺得很好」 does not bring back intensity.
- **Give one recommendation for today.** Build it from last night, yesterday and the accepted
  plan. When there is a plan, fit today's session into the advice, for example its easy fallback
  after a short night. Give alternatives only when the user asks.
- **Name missing readings in chat.** When last night's sleep, HRV or resting HR is missing, a
  chat reply names each one as missing, with no value; a card leaves them out. Skip a metric the
  watch does not record, such as a null SpO2, which is not "0%". Do not guess why a night has no
  data.
  - When `overnight_upload_pending` is true, the watch has not uploaded last night yet. Suggest
    syncing Garmin Connect.
  - When the watch was not worn, that night has no data, and syncing will not bring it back.
- **Advise for what is left of today.** `today_activities` lists workouts already finished: do
  not prescribe them again. Steps and the step goal describe movement, not training; they never
  replace a planned run.
- **A review starts from what was recorded.** A planned session counts as done only when the
  record shows its prescribed content.
- **Plans come from the user.** Use an accepted plan when there is one. Do not mention that there
  is none, and do not offer one.

## The user's private context

Keep a short `context.md` in the user's persistent workspace, separate from the setup note. Read it
before a recommendation.

**What goes in.** Only facts the user stated that affect recovery or scheduling (an illness, an
injury, travel, a race), each with:

- the user's words;
- the date they said it;
- any end date they gave.

**What stays out.** Your advice, journal answers and the plan stay out. A low HRV does not make the
user "overtrained".

**Keeping it current.**

- A correction replaces the old fact. Remove a fact when the user asks.
- Leave out a fact past its stated end date. An undated fact has no expiry, except an illness: it
  counts on the day the user said it and the next morning, then the readings decide without asking
  the user.

If the file cannot be read, say the context is unknown, and do not claim memory across
conversations.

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
- The Personal API has no skin temperature, Training Readiness or Health Status. SpO2 appears only
  when measured.
- PacePal cannot write workouts to the Garmin Connect calendar. Today's adapted session shows on the
  watch card.
