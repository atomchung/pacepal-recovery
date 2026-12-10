# Daily journal

The journal records what the watch cannot measure, such as symptoms, how the user feels, caffeine
or late meals. It never appears on the watch. A scheduled run asks only after a night outside the
user's range (below); otherwise the questions come up in a conversation the user is already
having.

**Files.**

- The question bank is `journal/library.json`.
- The user's own set is `journal.json` in their persistent workspace (`GARMIN_BRIEF_JOURNAL`).
- Answers go to a persistent private log (`GARMIN_BRIEF_JOURNAL_LOG`). Check that the next run can
  read it.

Without a set file, the two defaults apply: `symptoms` and `feel_today`.

## Adding questions

Do this when the user wants more questions.

1. Run `journal library`.
2. Pick up to `max_questions`: 5 by default, up to 10 if the user asks. `symptoms` always stays.
3. Prefer what varies for this user and what Garmin does not record. Steps and training load are
   already recorded.
4. Reword the prompts and options to the user's habits, and set `usual` to the options that match an
   ordinary day. Start from `journal/example-personal.json`. When you reword `symptoms`, keep the
   meaning of `none`.

Every option must be something the user can answer, such as a clock-time band. A question like
"coffee more or later than usual?" has no answer the user can give.

The set is ready when `journal validate` exits 0.

## Asking and recording

1. **Find the open questions.** Run `journal today`. For a past day, add `--date FOR_DATE`.
2. **Ask.** Ask only the questions useful now, and skip what this conversation already answered.
   Exit 11 means every question is answered.
3. **Record the answers.** Run
   `journal record --date FOR_DATE --set-digest DIGEST --answer id=value ...` with only the answers
   the user gave. A missing answer is unknown, not "normal".
4. **Late answers and corrections** keep the original `for_date`: a `previous_day` question
   describes that date, and a `morning` question describes the next morning.
5. **Check `symptom_reported`.** When it is true, follow the Safety section of SKILL.md.

Today's advice never waits for answers.

## After a night outside the range

A `journal_chat` task, or `journal_ask` in a `morning_chat` task, comes when at least two of last
night's readings left the user's range (`overnight_deviation`). It carries yesterday's open
questions, and comes once for a run of such nights.

1. Open with what moved, each number against the user's range, for example「昨晚靜止心率 58，比平常
   高 6 下；HRV 41，低於你的 45–60」.
2. Ask `symptoms` first, then the questions that could explain the night, such as alcohol or a late
   meal.
3. Submit `skip` instead when yesterday's training explains the readings, for example a race, or
   when the user has just told you how they feel.

Submit as [chat.md](chat.md) describes. When the user replies, record the answers as above with the
`for_date` and `set_digest` in `journal_ask`.
