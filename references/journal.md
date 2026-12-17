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

1. `weekly_review`, when present (below).
2. With `journal_ask.overnight_deviation`, open with what moved, each number against the user's
   range, for example「昨晚靜止心率 58，比平常高 6 下；HRV 41，低於你的 45–60」. Leave the numbers out
   when yesterday's training explains the night, such as a race, or the user has just told you how
   they feel.
3. One sentence per entry of `journal_ask.changes`: what changed, in the words of its `out_prompt`,
   `in_prompt` or `question_prompt`, and why (`reason`; `same_answer` is two weeks of the same answer).
   The user asking for it back is enough to undo it.
4. The questions, `symptoms` first, in the user's language, in the host's tappable form
   ([hosts.md](hosts.md)). Each option's `tap` is what a tap sends back.
5. With `journal_ask.first`, one line: if a question does not fit or its options do not match their
   day, say so in chat.

Submit `delivered` once it is sent. Nobody is reminded: an unanswered day stays blank, and the next
morning asks only its own questions. Today's advice never waits for answers. When a conversation
returns to questions left open, `journal today` lists the ones still open with their words; read
its whole output and ask those as written, options included.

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
   「昨天（12/16）」), what was recorded and what is still unknown. Add a reading only if they ask.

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

## Weekly review

`weekly_review` comes on Monday only when last week had enough sleep data. Write its `sections` in
order, one or two sentences each, and leave out what the evidence leaves out:

1. `conclusion`: the week in one sentence.
2. `body`: sleep, HRV and resting HR against the user's range (`nights_below`/`nights_above` of
   its `nights`) and the week before; from
   `recovery`, the low-recovery days the user still trained hard on. With `calibrating`, say the
   score was still calibrating.
3. `journal`: the days with symptoms, naming each `label`. With `score_vs_feel`, one sentence on how many of its `days`
   the score agreed with how the user felt, naming each `opposite` day, for example「7 天裡分數和你的
   體感 5 天一致；週三分數 82，你說 1 很差」; say a `calibrating` score was still calibrating. Then one
   sentence per comparison. A comparison shows an association, never a cause.
4. `next_week`: one focus; with `plan`, the sessions completed and missed.
