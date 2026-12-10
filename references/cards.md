# Watch cards

Read this for a `morning_card`, `morning_refresh` or `activity_card` task.

**What the task gives you.** The task carries:

- `evidence`: the dated Garmin facts, the user's personal ranges, and the accepted plan if there is
  one;
- `input`: the decisions you can make and the fields each one takes, with their length limits.

**What you do.** Read `context.md` and any journal answers first. Then write one JSON answer and
pipe it to the task's `submit.command`. `submit` checks the limits, names any field it refuses, and
publishes. The card is on the watch only when the result shows `set_card` with a version.

Use the watch's language: it is in the evidence, and Traditional Chinese, Simplified Chinese or
English. Numbers and units follow [COPY_AND_TYPOGRAPHY_SPEC.md](../COPY_AND_TYPOGRAPHY_SPEC.md).

## Morning card

You own today's recovery assessment and suggestion. Garmin supplies the measurements and ranges.

- **`recovery_score`.** Give your 0–100 estimate when the evidence supports one. It sets the pose
  and colour, and goes on the watch's Recovery page together with HRV, resting heart rate and
  sleep.
- **`state`.** Set it only when subjective feedback calls for another pose than the score gives. A
  pose that differs from the score needs a `headline`.
- **`headline`.** Today's conclusion, such as "EASY DAY" or 「輕鬆跑日」. A day name such as
  TODAY is not a conclusion.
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

**Choosing a different decision.**

- Choose `hold` when the private context holds an unresolved symptom. Then follow the Safety section
  of SKILL.md in chat.
- Choose `skip` only when no card should appear today.

`brief.py` decides on its own when the card waits for last night's sleep. It also publishes the
bedtime card that waited for the morning card.

For example, after a long run yesterday and an hour less sleep: "比平常少睡 1 小時、HRV 52 低於你的
58–72，今天的節奏跑改成輕鬆跑 30–40 分鐘。"

## Refresh today's advice

A `morning_refresh` task comes after one of three things:

- a published workout review;
- the user reaching the step goal;
- `morning --refresh` run in a conversation.

`detail` and the second face line say what is left of today. Subtract what `today_activities` shows
is done, for example "Run done; stretch and be in bed by 23:00".

**Keep the morning's assessment and any rest decision.** Leave out `headline`, so the face keeps
the morning's call; what is done goes in `detail` and the second line. `today_load` (steps,
intensity minutes, stress) describes the day so far. Steps alone never mean the training is done.

Choose `skip` when the advice does not change. The refresh replaces the long-press text quietly;
the face does not pop it up.

## Workout review

An `activity_card` task covers one recorded workout, together with the same day's morning context,
the plan and tonight's bedtime target.

**Write one sentence that helps the user decide what to do next.**

- Keep the morning's intensity cut or rest decision.
- Before a planned run after strength work, judge from today's evidence whether a break or a lighter
  run fits.
- Give a time range only when the evidence supports one. If the evidence supports a condition but
  not a duration, say when to check again.
- For sleep, use the bedtime target in the evidence; it holds across all of today's cards.
- If the context is thin, state what was recorded.

**Optional fields.**

- `plan`: confirms a remaining session in its accepted slot, with the same revised activity as the
  sentence. Leave it out when the session was cancelled, moved or is uncertain.
- `night_action`: only for an action within 30 minutes of a late workout.

Choose `record_only` when the workout adds nothing the user should act on.

**What `brief.py` handles.** It matches workouts to the plan only where one match is clear. It
reviews later workouts as further tasks, and it waits for Garmin when a workout has not synced.
