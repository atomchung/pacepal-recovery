# Weekly review

On Monday deliver `weekly_review` even without sleep or answers. If `unavailable`, say the
weekly records could not be read. Keep the journal independent. Opening or refreshing a page
does not answer or skip a question.

For `page` Space (Muse) or Page (Grok), use the user's existing private PacePal weekly page.
On confirmed first use, use assets/weekly-review/index.html as the layout and data contract.
Muse needs a fullstack Space with window.PacePalSource.listWeeklyReports() and an owner-scoped
upsertWeeklyReport keyed by weekStart. For a native Grok Page, reproduce the same sections,
week picker and missing values with native components bound to one `reports` data slot.
Keep the page private. Verify the rendered values separately from the write receipt.
If identity, privacy, compatibility or complete reads cannot be verified, use chat alone.

For private pages run `python3 scripts/weekly_page.py TASK_ID` with JSON on stdin.
Use host-confirmed values for `viewer`, `owner`, stable `page` ID and `private` (boolean).
Repeat the requested write and verification until verified or acknowledged for the current week.
Earlier unsent weeks may be returned first. Stop on failure and leave them for the next review.
Only the report projection belongs on the page. Never copy private answers into a report.

- Muse: include `complete:true` and the full `reports` list. On upsertWeeklyReport write report,
  read back and run again. Link on verified.
- Grok: set PACEPAL_GROK_STORE to the same Bot-private persistent directory each run.
  Require host confirmation of private storage. If only shared storage is available, use chat alone.
  Use newEmptyPage=true only immediately after creating a new blank private Page. Missing history
  on an existing Page means stop. The Page source can contain outdated initial values.
  On replaceData put reports into the fixed page's data slot without changing its layout.
  After host success rerun with receipt containing the returned page ID, the prepared revision
  and success=true. Link on acknowledged. This confirms the write, not a rendered preview.
  Serialize Page updates. Always prepare again before retrying, never replay an old payload.
  If a retry expires, the next full update also carries the unacknowledged weeks.

On failure or textOnly give the full report in chat. Retry only the page without resending chat.

Use report.summary and its delta for displayed totals and differences. Include the date range, coverage and missing data.
Write the available sections briefly:

1. `conclusion`: one short sentence on its own line, without figures. Put all numbers in the body.
   Lead with comparable progress or a sustained recovery deviation, for example
   「這週睡眠穩定，但恢復指標連續偏離平常範圍。」 More minutes alone do not establish progress.
2. `body`: Put any activity totals here, before the next-week focus. Include sleep, HRV and resting HR against the user's range (`nights_below`/`nights_above` of
   its `nights`) and the week before. For each `recovery.trained_hard_on` date, name the
   activity from report.days and say the load was high despite low recovery. With `calibrating`, say the
   score was still calibrating.
3. `journal`: the days with symptoms, naming each `label`. With `score_vs_feel`, one sentence on how many of its `days`
   the score agreed with how the user felt, naming each `opposite` day, for example「7 天裡分數和你的
   體感 5 天一致；週三分數 82，你說 1 很差」; say a `calibrating` score was still calibrating. Then one
   sentence per comparison. A comparison shows an association, never a cause.
4. `next_week`: always close the review with one sentence on next week’s focus, even without a plan. With `plan`, first
   report recorded sports and durations, missed sessions and substitutions. A sport match
   alone cannot confirm the planned intensity, intervals or sets.

In private chat, relate the recorded week to an active goal in `private_context` only
when those records measure the goal. If the goal is two walks and two walks were recorded,
say so. Total active minutes alone cannot establish that. Keep the goal out of the page and
watch summary. The next focus is advice, not an accepted session.
