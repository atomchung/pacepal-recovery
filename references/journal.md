# Daily questions and weekly review

The journal records what the watch cannot measure, such as symptoms, how the user feels, caffeine
or late meals. It never appears on the watch. Each scheduled morning, after the advice, the chat
brings the day's questions; on Mondays the weekly review comes first. With the `journal` service
off nothing is asked, and the review still comes.

**Files.**

- The question bank is `journal/library.json`.
- The user's own set is `journal.json` in their persistent workspace (`GARMIN_BRIEF_JOURNAL`).
  Without one the first set applies, and a change saves it to the state directory.
- Answers go to a persistent private log (`GARMIN_BRIEF_JOURNAL_LOG`), with the morning readings
  next to it. Check that the next run can read them.

## The morning's questions

They come as `journal_ask` in a `morning_chat` task, after the reading and any fact's `question`,
or in a separate `journal_chat` message after the morning card. Write that message in this order:

1. [Weekly review](weekly.md), only with `weekly_review`.
2. With `journal_ask.overnight_deviation`, open with what moved, each number against the user's
   range, for example「昨晚靜止心率 58，比平常高 6 下；HRV 41，低於你的 45–60」. Leave the numbers out
   when yesterday's training explains the night, such as a race, or the user has just told you how
   they feel.
3. One sentence per entry of `journal_ask.changes`: what changed, in the words of its `out_prompt`,
   `in_prompt` or `question_prompt`, and why (`reason`).
   For `same_answer`, say the last 14 valid answers were identical (「最近 14 次答案都一樣」).
   Say「連續兩週答案都一樣」only when the answer dates confirm 14 consecutive days.
   The user asking for it back is enough to undo it.
4. Ask `symptoms` first. In plain text send all questions together, listing every option
   under each question for a one-line reply. Omit sample answer strings. Use each question’s `observation_date`.
   In the default set, symptoms and energy refer to this morning, habits to yesterday.
   For a past set use the actual date for each item, even if the prompt says “today”.
   The tap date is a storage key.
   Use the user's language and the host's tappable form
   (its `host-KIND.md`, KIND from `--host`). Each option's `tap` is what a tap sends back.
5. With `journal_ask.first`, one line: if a question does not fit or its options do not match their
   day, say so in chat.

Today's advice never waits for answers. Leave unanswered days blank, send no reminders and
ask only that morning's questions the next day.

When the user returns to finish, respond to what they just said first. Check `journal today`
silently. Ask only the open questions as written, without recounting the lookup or past answers.

## Recording answers

1. Run `journal record --reply TEXT` with the user's reply as sent. Taps carry the day they
   describe. A line of numbers or an option's words needs the questions' day and set:
   `journal record --date FOR_DATE --set-digest DIGEST --reply TEXT`, with `--question ID` when it
   answers one question (Muse).
2. When it cannot read a sentence, run `journal record --date FOR_DATE --set-digest DIGEST --answer id=value ...`
   with only the answers the user gave. A missing answer is unknown, not "normal".
3. Late answers and corrections keep the date the questions were asked for: a `previous_day`
   question describes that date, and a `morning` question the next morning.
4. When `symptom_reported` is true, follow the Safety section of SKILL.md.
5. Tell the user which day the answers were recorded for (the result's `for_date`, such as
   「昨天的紀錄，含今早的感受」), separating morning answers from the prior day's habits.
   Say what remains unknown. Add a reading only if they ask.

## When the user talks about the questions

Change the set yourself, without asking the user to confirm, and say in that reply what changes:

| The user says | Run |
| --- | --- |
| A question does not apply:「每天都這樣」「我沒有這習慣」 | `journal change --kind not_applicable --question ID`; it is swapped the next morning |
| The options do not match their day:「昨天沒吃晚餐」 | `journal change --kind misfit --question ID` |
| Something that may affect recovery:「最近常加班」 | `journal change --kind add --question ID`, or `--custom` with a question of your own |
| They want a question or its old options back | `journal change --kind revert --question ID` |

When a misfit result says `rewrite_due`, write new options and run
`journal change --kind rewrite --question ID --options JSON --usual VALUES`. Its comparisons start
over; the old answers stay.

Every option must be something the user can answer, such as a clock-time band: "coffee more or later
than usual?" has no answer the user can give. Word prompts and options to the user's habits, and
set `usual` to the options of an ordinary day. Keep the meaning of `none` in `symptoms`.

When the user asks how the score matched how they felt, run `journal scores` (the last 14 days;
`journal scores --days 30` for more) and list each day's date, score, `score_version`, whether it
was `calibrating`, and their feel. It holds their answers, so it stays in the chat and goes on no card.

During setup, record the onboarding answer with `journal change --kind add --question ID` (or
`--custom`) before the first scheduled morning: it becomes the third question of the first set.
