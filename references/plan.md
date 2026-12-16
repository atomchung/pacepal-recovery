# Weekly plan

Start this only when the user asks for a plan or a change to one. Recovery advice works without
one. This plan belongs to PacePal; it does not read or change a Long Run Hybrid Coach plan.

## Make a plan

1. **Read the history.** Run `coach history --days 28` for the real run volume, how often the user
   does strength work, and recent sessions.
2. **Collect what is missing.** For a new plan, ask only for missing goals, availability and
   constraints. For an existing plan, confirm which sessions stay.
3. **Write a private draft.** It holds `sessions[]`. Each session has:
   - `date`;
   - `sport`: `run`, `strength`, `cross` or `rest`;
   - `intensity`: `rest`, `easy`, `moderate` or `quality`;
   - `title`;
   - either `watch_plan` (one watch page of text) or structured `steps`, with an optional
     `easy_fallback`.

   Steps hold distances in metres and paces in seconds per kilometre whatever unit the user speaks:
   8:00 per mile is 298.3. Show them back in the user's unit, as the result's `units` says when the
   watch is set to miles.

   Add `start_time` (`HH:MM`) only for times the user confirmed. It orders the sessions and
   schedules nothing.
4. **Validate it.** Run `coach validate --plan DRAFT`. Show the dated sessions, take edits, and
   validate again.
5. **Save it after the user accepts that version.** Save it as the active plan and set
   `GARMIN_COACH_PLAN`, or pass `--plan` to `setup` so the host jobs carry it. When the user drops
   the plan, run `setup` with `--no-plan` and make the host jobs match.

## Revise a plan

Run `coach reconcile --plan FILE` to compare planned and actual sessions. Each session comes back as:

- `completed`, `missed`, `rest_honored`, `trained_on_rest`;
- `pending_today`, `upcoming`;
- `needs_review`.

Unmatched workouts are in `unplanned`. A session counts as completed only when a recorded workout
matches it. When several could match, leave it for the user to decide.
