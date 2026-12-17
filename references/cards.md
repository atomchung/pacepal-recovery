# Watch cards

Read this for a `morning_card`, `morning_refresh`, `activity_card` or `bedtime_card` task. The task's
`input` gives the fields, their limits and the rules for each decision; this guide adds what to judge.

**Before you write.** Read the task's `private_context` and any journal answers first. Let the facts
shape the call, but keep the user's words off the card: card text passes through Wrist Bridge, so it
says what to do today (an easy run) and not what they told you (their race). Apple Health values and
the reasons drawn from them stay off the card too; they may only make it more conservative
([apple-health.md](apple-health.md)).

**Language.** Write in the evidence's `card_lang`: Traditional Chinese (`zht`), Simplified Chinese
(`zhs`) or English (`en`), the watch's language unless the user chose another. Name activities in it,
not with Garmin type keys such as `running`. Numbers and units follow
[COPY_AND_TYPOGRAPHY_SPEC.md](../COPY_AND_TYPOGRAPHY_SPEC.md), and the evidence's `units` when it has
one.

**After `submit`.** The card went out only when the result shows it `published` or `rewritten` with a
`ver`.

## Morning card

You own today's suggestion; PacePal computes the recovery score from the user's readings.

- **`recovery_score`.** A 0–100 score in the evidence, which you cannot change. It goes on the
  watch's Recovery page with HRV, resting heart rate and sleep. The score sees only Garmin readings:
  a pain or symptom the user reported, today or still open in their context, makes your advice easier
  than its pose.
- **`calibrating`.** True while Garmin is still setting the user's HRV range or fewer than two
  recent nights have a sleep score. Say so in `detail` and in chat, for example 「個人範圍建立中，
  分數校準中」.
- **`headline` and `state`.** The headline is today's conclusion, such as "EASY DAY" or 「輕鬆跑日」.
  When your advice is easier than the score's pose, for example for soreness, symptoms or what the
  user said, set `state` to that easier pose and say why in the headline.
- **The second face line.** Prefer `suggest` to `sub`, with one activity and its minutes.
- **`detail`: one paragraph on the reader page.**
  1. Name the two or three readings that explain today, at least one with its number. The others may be
     short phrases the data bears out, such as 「睡眠接近需求」. The Recovery page already shows all four.
  2. Give the suggestion.
  3. If there is a plan, say how the planned session fits.
- **`plan`.** Only for an accepted session that still applies today.

**Without a plan.** Suggest one activity or intensity from:

- the 28-day activity mix (`recorded_days_by_activity`);
- yesterday's workouts;
- today's recovery.

A suggestion creates no scheduled session and no missed workout. An empty activity mix does not
establish a habit.

**Without last night's data.** With `no_overnight_data` in the evidence, base today on training load,
yesterday's workouts, the plan and journal answers. Write only the advice: the card already says that
last night's sleep has not arrived.

**Choosing `skip`.** Choose it only when no card should appear today. A day the user is unwell still
gets a card: today's advice without training, as the Safety section of SKILL.md says.

For example, after a long run yesterday and an hour less sleep: "比平常少睡 1 小時、HRV 52 低於你的
58–72，今天的節奏跑改成輕鬆跑 30–40 分鐘。"

## Refresh today's advice

A `morning_refresh` task rewrites today's advice for the rest of the day: after the last workout, when
the user reaches the step goal, or from `morning --refresh` when the chat changed the day.

`detail` and the second face line say what is left of today. Subtract what `today_activities` shows
is done, for example "Run done; stretch and be in bed by 23:00".

**Keep the morning's assessment and any rest decision.** What is done goes in `detail` and the second
line. `today_load` (steps, intensity minutes, stress) describes the day so far. Steps alone never mean
the training is done.

Choose `skip` when the advice does not change. Where the rewrite shows follows from the card that
carries the moment: next to a workout review or the step-goal card it goes to the long-press only;
from the chat, or with a workout recorded without a card, it goes on the face.

## Workout review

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

- `plan`: the same revised activity as the sentence, in its accepted slot. Leave it out also when the
  session was moved.
- `night_action`: only for an action within 30 minutes of a late workout. The card then leaves 30
  minutes after the workout.
- `bedtime`: when the workout changes the night, for example a hard late session.

## Bedtime card

The evening run hands you tonight's bedtime card once a night, already sized from Garmin's sleep need
and the wake time. [chat.md](chat.md) explains the time when the user asks.

Choose `publish` when today's context changes the night: a hard day, a short night behind, an early
start. Choose `skip` when the card already says it.
