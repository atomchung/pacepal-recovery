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

Use report.summary and its delta for totals and differences. Keep the full report available.
In chat, make the week clear and choose the findings that change what the user can do next.
Use the available sections:

1. `conclusion`: lead with a meaningful comparison or pattern. More minutes alone do not prove progress.
2. `body`: relate recorded activity to recovery and the user's own history. Explain missing
   coverage or calibration when it changes the interpretation. Check high loads on low recovery days.
3. `journal`: highlight useful contrasts with how the user felt. Treat associations as clues,
   not causes. Keep sensitive details in chat.
4. `next_week`: suggest a practical focus. Respect the accepted plan and distinguish recorded
   activity from completing a specific prescription. A matching sport alone is insufficient.

In private chat, relate the recorded week to an active goal in `private_context` only
when those records measure the goal. If the goal is two walks and two walks were recorded,
say so. Total active minutes alone cannot establish that. Keep the goal out of the page and
watch summary. The next focus is advice, not an accepted session.
