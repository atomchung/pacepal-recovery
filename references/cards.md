# Watch cards

Read this for a `morning_card`, `morning_refresh`, `activity_card` or `bedtime_card` task.

**What the task gives you.** The task carries:

- `evidence`: the dated Garmin facts, the user's personal ranges, and the accepted plan if there is
  one;
- `input`: the decisions you can make and the fields each one takes, with their length limits.

**What you do.** Read the task's `private_context` and any journal answers first. Let the facts shape the call,
but keep the user's words off the card: card text passes through Wrist Bridge, so it says what to do today
(an easy run) and not what they told you (their race). Apple Health values and the reasons drawn from them
stay off the card too; they may only make it more conservative ([apple-health.md](apple-health.md)). Then write one JSON answer and
pipe it to the task's `submit.command`. `submit` checks the limits, names any field it refuses, and
publishes. The card is on the watch only when the result shows `set_card` with a version.

Write in the evidence's `card_lang`: Traditional Chinese (`zht`), Simplified Chinese (`zhs`) or
English (`en`), the watch's language unless the user chose another. Name activities in it, not with
Garmin type keys such as `running`.
Numbers and units follow [COPY_AND_TYPOGRAPHY_SPEC.md](../COPY_AND_TYPOGRAPHY_SPEC.md), and the
evidence's `units` when it has one.

## Morning card

You own today's suggestion; PacePal computes the recovery score from the user's readings.

- **The evidence's `recovery_score`.** A 0–100 score with the readings it `used` and those
  `missing`. Its pose (67+ push, 34–66 easy, 0–33 rest) is the highest the card can show, and the
  score goes on the watch's Recovery page with HRV, resting heart rate and sleep. You cannot change
  it. When it is null, write the `headline` yourself; the pose is then easy or rest. The score sees
  only Garmin readings: a pain or symptom the user reported, today or still open in their context,
  makes your advice easier than its pose.
- **`calibrating`.** True while Garmin is still setting the user's HRV range or fewer than two
  recent nights have a sleep score. Say so in `detail` and in chat, for example 「個人範圍建立中，
  分數校準中」.
- **`state`.** Set it only for a day easier than the score's pose, such as soreness, symptoms or
  what the user said, with a `headline` that says why. A higher pose is refused.
- **`headline`.** Today's conclusion, such as "EASY DAY" or 「輕鬆跑日」, matching the pose: when
  your advice is easier than the score's pose, set `state` to that pose. A day name such as TODAY
  is not a conclusion.
- **`suggest` or `sub`: the second face line.** Prefer `suggest` with one activity and its minutes,
  for example `{"activity": "輕鬆跑", "minutes": "30-45"}`.
- **`detail`: one paragraph on the reader page.**
  1. Name the two or three numbers that explain today: the Recovery page already shows all four.
  2. Give the suggestion.
  3. If there is a plan, say how the planned session fits.
- **`plan`.** Only for an accepted session that still applies today.

**Without a plan.** Suggest one activity or intensity from:

- the 28-day activity mix (`recorded_days_by_activity`);
- yesterday's workouts;
- today's recovery.

A suggestion creates no scheduled session and no missed workout. An empty activity mix does not
establish a habit.

**Without last night's data.** With `no_overnight_data` in the evidence, last night's sleep
has not reached Garmin: late, or never recorded. Base today on training load, yesterday's workouts,
the plan and journal answers, and write only the advice: the card already says so.

**Choosing `skip`.** Choose it only when no card should appear today. A day the user is unwell still
gets a card: today's advice without training, as the Safety section of SKILL.md says.

`brief.py` decides on its own whether the card waits for last night's sleep. It also publishes the
bedtime card that waited for the morning card.

For example, after a long run yesterday and an hour less sleep: "比平常少睡 1 小時、HRV 52 低於你的
58–72，今天的節奏跑改成輕鬆跑 30–40 分鐘。"

## Refresh today's advice

Today's advice is the morning card rewritten for the rest of the day. It reaches you in three ways:

- `today` in your workout answer (see Workout review);
- a `morning_refresh` task after the user reaches the step goal;
- a `morning_refresh` task from `morning --refresh`, run when the chat changed the day.

`detail` and the second face line say what is left of today. Subtract what `today_activities` shows
is done, for example "Run done; stretch and be in bed by 23:00".

**Keep the morning's assessment and any rest decision.** Leave out `headline`, so the face keeps
the morning's call; what is done goes in `detail` and the second line. `today_load` (steps,
intensity minutes, stress) describes the day so far. Steps alone never mean the training is done.

Choose `skip` when the advice does not change. Where the rewrite shows follows from the card that
carries the moment: next to a workout review or the step-goal card it goes to the long-press only;
from the chat, or with a workout recorded without a card, it goes on the face.

## Workout review

An `activity_card` task covers one recorded workout, together with the same day's morning context,
the plan and tonight's bedtime card. `activity.ended_minutes_ago` says how long ago it ended.

**Publish by default.** Choose `record_only` only when a review would add nothing, for example a
short walk on a rest day. How long ago the workout ended is no reason on its own: the card stays
until local midnight, and tonight's bedtime card replaces it.

**Write one sentence about this workout that helps the user decide what to do next.**

- Keep the morning's intensity cut or rest decision.
- Before a planned run after strength work, judge from today's evidence whether a break or a lighter
  run fits.
- Give a time range only when the evidence supports one. If the evidence supports a condition but
  not a duration, say when to check again.
- If the context is thin, state what was recorded.

**Optional fields.**

- `plan`: confirms a remaining session in its accepted slot, with the same revised activity as the
  sentence. Leave it out when the session was cancelled, moved or is uncertain.
- `night_action`: only for an action within 30 minutes of a late workout. The card then leaves 30
  minutes after the workout; past those 30 minutes `submit` refuses it.
- `today`: today's advice for the rest of the day, with the fields of a refresh. Give it in the same
  answer when the workout changes what is left of today; the review covers only the workout. It
  needs `morning_context`.
- `bedtime`: tonight's bedtime card rewritten (`detail`, optional `headline` and `sub`) when the
  workout changes the night, for example a hard late session. Its time window stays. It needs
  `bedtime_context`.

**What `brief.py` handles.** It matches workouts to the plan only where one match is clear. It
hands later workouts out as further tasks, oldest first, and it waits for Garmin when a workout has
not synced. A wrong `today` or `bedtime` refuses the whole answer before anything is written.

## Bedtime card

`brief.py` publishes tonight's bedtime card from Garmin's sleep need and the wake time. The evening
run sizes it again and hands it to you once a night as a `bedtime_card` task, with the day's workouts,
load and morning advice. After a workout the review task carries the resized card; wake sources are in
[chat.md](chat.md).

Choose `publish` with `detail` when today's context changes the night: a hard day, a short night
behind, an early start. Keep the in-bed time the card already shows; `headline` and `sub` stay
unless you give them. Choose `skip` when the card already says it: the machine-made card stays.
