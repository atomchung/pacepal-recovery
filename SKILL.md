---
name: pacepal-recovery
description: Set up or resume personal Garmin recovery summaries in chat or on the PacePal watch face. Use for a first reading, morning briefs, bedtime cards, post-workout reviews, private daily journal questions, service status, or an optional weekly plan adapted to recovery.
---

# Garmin recovery brief

Use `scripts/brief.py` to read dated Garmin facts. Write the day's recommendation using the user's private context and any accepted Recovery plan. Use the person's chosen chat or watch channel.

## Start or resume from the guide

Use the language and delivery channel the user chose. Open the complete project in their private workspace. Check that the scripts can run with `python3 scripts/brief.py --help` (Python 3.9+). Locate the host’s private secret field or private key-file location. Confirm outbound Garmin access with the key check below. For watch delivery also check access to the user's Wrist Bridge. If the repo is inaccessible, ask for the authorized package before guiding the user to enter credentials. A host that can only read links can explain setup but cannot run this assistant.

Read the user's request, private setup note and `python3 scripts/brief.py services status` first. For ongoing service, inspect the current host jobs, including on older installations without a saved selection. A request for one summary goes straight to the Garmin check and preview.

For new ongoing use, personalize only the private morning questions by default. Do not ask about a weekly plan or create one unless requested. An older generic watch setup message mentioning workouts does not select a plan. Ask only for missing connection or timing details for requested services. For two separately saved workouts, retain each activity identity; a second event inside the Bridge cooldown wakes the assistant again after the cooldown.

Save the complete agreed selection once, e.g. `python3 scripts/brief.py services select morning journal --channel watch --tz Asia/Taipei`. Keep previous choices outside the requested change. This saves preferences only. In the user's private workspace, retain the next unfinished step and host job IDs. Keep credentials, codes, health readings and answers out of this note. Continue with the connections and jobs below.

### 1. Connect the assistant

- **Delivery in chat (from either entry).** Skip Bridge and the watch face. Set the user's timezone and verify Garmin, then deliver the private preview below. Stop here if the user only wants one summary.
- **Delivery to the watch (from either entry).** For an existing pairing, run `python3 scripts/brief.py watch-status` first. Report `paired`, the last reported version and sync time. If the watch has yet to report its version, leave it pending. For a new pairing, first confirm Agent Mode is available on the installed face. Follow the pairing steps in the [English guide](README.en.md) or [繁體中文指南](README.md). If the user started on the website, add watch delivery only when requested. On an installation without Agent Mode offer the chat path. Verify Garmin independently. For a new pairing, or an explicitly requested test on an existing watch, use `python3 scripts/brief.py check --bridge` once. It writes a 40-minute test card to the day slot. A positive `test_card_ver` confirms Bridge acceptance. Record watch receipt only after the user sees SETUP OK or 連線成功 and can open the card.
- **Garmin.** Set `GARMIN_BRIEF_TZ` to the user's timezone. Guide the user to [Garmin Connect key settings](https://connect.garmin.com/app/settings/personalApiToken). Have them enter the key in their host's Secrets as `GARMIN_PERSONAL_API_KEY` or directly into a local mode-600 `~/.config/garmin/connect-personal-api-key`. Run `python3 scripts/brief.py check`. Require `key_verified: true` for a live key. Fixture checks do not produce this receipt. Give one private input instruction, e.g. “把金鑰存進 Secrets 的 GARMIN_PERSONAL_API_KEY，存好告訴我。” A pasted key in this conversation exposes it. If exposed, advise replacing the affected credential: revoke and replace an exposed Garmin key, or re-pair a watch whose Bridge token was exposed.

For a requested private reading, run `python3 scripts/brief.py morning --preview`. Report the date and available sleep duration, overnight HRV and resting heart rate in the user's language. Label missing readings. If all are missing, use other available evidence and explicit context for a qualified recommendation. Leave the reason for a missing measurement unknown unless the user or device confirms it. When `overnight_upload_pending` is true, last night's sleep is not in Garmin and resting heart rate is withheld, because before that upload it reads worse than reality. Suggest syncing and retrying when the user wore the device. The preview leaves the daily send marker untouched.

### 2. Agree on the daily questions

For ongoing use unless the user declines questions, follow **Daily journal** below to save the confirmed personal questions and validate the set. Read back its prompts, options and usual answers. Use the same private set and persistent answer log when the user enters a relevant conversation. Do not schedule questions or proactive notifications. The first summary can arrive before any answers.

### 3. Confirm delivery

Keep any accepted plan. Only an explicit request to add or revise one starts the **Optional coach workflow** below. Offer on-demand operation and quiet card updates. Do not create proactive notification or journal jobs. Preserve the pairing. Verify the agreed service against the host jobs as described below. Report an unavailable job list as unknown.

The watch morning card appears only once last night's sleep reaches Garmin (see **Morning card waits for sleep**), so watch morning service needs the registered webhook. It is the same endpoint as post-workout, set up as in the guide's workout section, and the workflow routes by `reason`. List it as a `morning` job with `trigger: "webhook"`, and keep at least one scheduled morning run, such as the user's usual morning time, in case a wake is lost. A host that cannot receive webhooks needs a morning run every hour from 06:00 to 18:00 local, both included, instead; the 18:00 run ends the day like Bridge's 18:00 wake. Create those runs only after the user agrees at setup. Completion: `services status --jobs -` reports no `gaps`; on a host without webhooks, only the `webhook` gap remains and the agreed hourly runs appear in the host jobs.

### Check enabled services

For “what is enabled?”, read the host's current PacePal jobs for this user. On Grok use Routines; on Dot use Scheduled and Activity. Match each job's actual instructions to its service. Use `services status --jobs -` with a JSON array on stdin containing one row per job and service, for example `[{"id":"morning-1","service":"morning","channel":"watch","trigger":"schedule","enabled":true,"next_run":"2030-01-02T07:15:00+08:00"}]`. Use the actual host ID, channel, enabled flag and next run. An event job has `trigger: "webhook"` and no next time. Give the user the enabled services, next local deliveries and any missing or paused jobs. If listing is unavailable, omit `--jobs`; `host_jobs: null` means unknown. An empty verified list means no observed jobs. `gaps` lists what a watch morning service lacks: an enabled webhook job (`webhook`) or an enabled scheduled morning run (`schedule`). Report each; for `webhook`, say whether hourly morning runs cover it. For watch delivery, `watch-status --receipts` adds Bridge card versions, reported views and per-date workout counts. Confirm the user actually saw the first card separately.

## Commands

| Command | Prints on exit 0 |
| --- | --- |
| `python3 scripts/brief.py watch-status [--tz Asia/Taipei]` | `paired`, last reported `app_version`, `last_sync_at` and `last_sync_local`; reads Bridge status without sending a card |
| `python3 scripts/brief.py pair --code CODE [--bridge-url URL]` | `status` is `paired`; claims the 8-character watch code via `POST /v1/pair/claim` and saves the token silently to `~/.config/garmin/wrist-bridge-token` (mode 600) |
| `python3 scripts/brief.py morning --preview --full [--plan FILE]` | read-only personal baselines and accepted sessions for a chat-only assessment. Use the published version when watch service is enabled. |
| `python3 scripts/brief.py morning --post [--plan FILE]` | `awaiting_agent` with dated evidence, or `published` with the existing assessment; exit 10 `awaiting_sleep` while a usual wearer's sleep is not in Garmin; exit 11 `sleep_missing` from 5 minutes before local 18:00 |
| `python3 scripts/brief.py morning --post --coach-detail TEXT [--coach-plan TEXT] [--recovery-score N] [--target-load LOW HIGH]` | publishes the final recommendation and any confirmed session detail |
| `python3 scripts/brief.py bedtime [--post or --preview]` | `status` is `due` with `in_bed_by`, `remind_at`, `usual_sleep_start`, habit deltas and `sleep_basis` (`usual` when today's sleep is missing and the usual need and wake time size tonight); exit 10 `later` while a usual wearer's sleep is missing before local 18:00 |
| `python3 scripts/brief.py activity [--plan FILE]` | `status` is `ready` with one synced activity and `remaining_activities`; when a plan match is confirmed, also `planned_session` |
| `python3 scripts/brief.py activity --post --preview` | read-only preview for coaching the selected `activity.id`; `morning_context` can be null |
| `python3 scripts/brief.py activity --post --activity-id ID --coach-detail TEXT [--coach-plan TITLE]` | publishes a card for that recorded activity with the reviewed coaching sentence |
| `python3 scripts/brief.py activity --post --activity-id ID --record-only` | records an explicit decision to skip the card for the selected activity |
| `python3 scripts/brief.py coach history [--days 28]` | `status` is `ready` with rolling 7-day run km, strength counts, load, volume delta, and recent activities |
| `python3 scripts/brief.py coach reconcile --plan FILE [--days 14]` | `status` is `ready` with a status per planned session (`completed`, `missed`, `rest_honored`, `trained_on_rest`, `pending_today`, `upcoming`, or `needs_review`). Unmatched records are listed in `unplanned` |
| `python3 scripts/brief.py coach validate --plan FILE` | `status` is `ok` with validated sessions and rendered `<= 72`-char `watch_plan` previews (offline; exits 2 on invalid plan structure or watch text) |
| `python3 scripts/brief.py journal library [--lang zht\|en]` | the question bank (`journal/library.json`) with ids, options, and default `usual` values |
| `python3 scripts/brief.py journal validate [--journal FILE]` | `status` is `ok` for the personal set (exits 2 naming the configuration problem) |
| `python3 scripts/brief.py journal today [--journal FILE] [--date D] [--force]` | `status` is `ask` with `for_date` (yesterday) and today's questions; exit 11 when all current questions for that date are answered |
| `python3 scripts/brief.py journal record [--date D] [--set-digest HASH] --answer id=value ... [--note TEXT]` | `status` is `recorded` with `unanswered`, `corrected`, and `symptom_reported` |
| `python3 scripts/brief.py journal review [--days 90]` | per question `usual_days`, `unusual_days`, `comparable` (5 of each), and `no_variance` (last 14 answers all one side) |
| `python3 scripts/brief.py check [--bridge]` | key source, timezone, and (with `--bridge`) watch sync status, `watch_lang`, expected delivery wait, and 40-minute setup test card |

Options:
- `--post`: stateless cloud mode (no local `sent.json`); checks `GET /v1/agent/status` before calling Garmin and records only the operation shown in `bridge.action`.
- `--lang en|zht|zhs` (or env `GARMIN_BRIEF_LANG`): override watch card language. When omitted in `--post` / `check --bridge` mode, `brief.py` follows `watch_lang` reported by PacePal (`zht` -> Traditional Chinese, `zhs` -> Simplified Chinese, `eng`/`other`/missing -> English fallback).
- `--plan FILE` (or `GARMIN_COACH_PLAN`): use the accepted Recovery plan. Check its date before attaching any session. An absent plan leaves recovery-only advice available.
- `bedtime --wake HH:MM`, `--buffer N`, `--lead N`: planned wake time (default Garmin optimal window end), fall-asleep buffer (default 30m), personal reminder lead time (default 60m before tonight’s estimated in-bed time). Leave workout-gap and phone fallback options unset.
- `--text`: print short Traditional Chinese text instead of JSON (chat-only schedulers without an LLM).
- `--force`: explicitly refresh a completed slot when required, such as the evening bedtime recalculation. For activity processing, use the normal command and its delivery receipts.

| Exit | Meaning | What to do |
| --- | --- | --- |
| 0 | Facts or disposition returned | Check `bridge.action` and version before reporting publication |
| 10 | Not ready yet, including `awaiting_sleep` | Stop; wait for the next scheduled run or wake |
| 11 | Already done, held, superseded, expired, or `sleep_missing` | End the scheduled run quietly. In a user-requested check, explain the returned result. |
| 2 | Configuration error | Fix env vars or flags named in JSON `reason` |
| 3 | Garmin or Bridge refused credentials | Keep the error available for a user-requested status check |
| 4 | Rate limit (`429`) | Stop for today |
| 5 | Network or 5xx error | Stop; next scheduled run retries |

## Private context and quiet delivery

Before a relevant recommendation, read a small private `context.md` in the user's persistent workspace, separate from the setup note. Keep only explicit user-provided facts that affect recovery or scheduling, their last confirmed date and any stated end date. Do not copy journal answers or the accepted plan. Save only what the user stated. For example, a low HRV reading does not establish that the user is overtrained. A correction replaces the conflicting fact; remove an item when the user asks. Show the current note on request. At read time exclude facts past their explicit end date; do not invent an expiry for an undated fact. An unresolved symptom is not resolved by the passage of time. Ask only when an ambiguity matters for the decision. If private persistence or reading fails, say so and treat the context as unknown; claim cross-conversation memory only after read-back in a new session.

The journal stays in its existing private log. Relevant conversations may continue pending questions; no proactive questions, phone fallback, vibration or notification jobs. Do not alter existing host schedules without authorization. Internal sync or an already authorized wake is not a user notification. The user can still ask at night. Recovery and Long Run Hybrid Coach have separate data and plans.

Bedtime starts at the agreed `show_at`. After its action time, the watch retains the dated goal and detail until a later morning card arrives or the night is withdrawn or replaced. A workout can temporarily take priority. “Syncing” (同步中) describes pending updates. While waiting, preserve the underlying read or delivery result. Leave the card untouched while drafting. For example, “Preparing your morning” belongs in neither the night nor the morning slot.

For unresolved pain, illness, chest pain or dizziness, or when a scheduled job cannot check its private safety context, run `morning --post --hold` and verify `held`. Keep the reason in private chat. While the hold applies, process activities as records only. Use `morning --post --withdraw` or `activity --post --withdraw` for a correction to that slot. Explain material revisions in the conversation. Use `--force` with a reviewed morning replacement only after checking the new evidence; ordinary sync and repeat reading keep the same conclusion.

### Processing synced activities

**Watch.** Follow [the published post-workout workflow](workflows/post-workout.md) for both manual and automatic reviews. A webhook wake carries `reason`: `activity_completed` starts that workflow and `morning_awaiting_sleep` starts [the morning sleep workflow](workflows/morning-sleep.md); end any other reason without action. For a Git-backed routine, run `git pull --ff-only origin main` in the existing release checkout before opening the workflow. Require a clean tracked checkout and HEAD matching the fetched FETCH_HEAD before following the workflow. Stop before publishing if these checks or the update fail.

**Chat.** Run `python3 scripts/brief.py activity --preview` without `--post`. Send the review in the selected private chat using the date and activity ID as its delivery key. After confirmed delivery, run `activity --activity-id ID` to mark that record in local state. A failed send leaves it pending. Serialize workers and use the host’s delivery receipt to resolve an uncertain send before retrying.

After a confirmed chat acknowledgment, check `remaining_activities`. If positive, preview the next activity. Exit 10 leaves the activity pending. Exit 11 ends a duplicate attempt. If Garmin has not synced, review it when the athlete returns or an existing authorized catch-up runs.

## Per-run execution order (watch-face mode)

Read private context and relevant journal entries before interpreting the preview. For morning watch service, run `morning --post`. On `status=published`, finish a scheduled retry silently. For a user-requested check, return that version’s headline, target, sentence and plan. On `awaiting_agent`, review the dated evidence and draft one recommendation in the watch’s language. Garmin supplies measurements and personal ranges. You own the recovery assessment and today's load target. For an evidence-backed estimate, supply `--recovery-score N` (0–100) and/or `--target-load LOW HIGH` (Garmin activity-load units). Without an accepted session, use `personal_training_load.recorded_days_by_activity` (distinct days per known activity in the dated 28-day baseline), yesterday's actuals and recovery to suggest one suitable activity or intensity in the detail. A null or empty mix cannot establish a habit. A suggestion creates no scheduled session, missed workout or next plan. Review the activity actually completed even if different. Use measured training days, coverage and current context. Omit each unsupported number. Explain the reason and how the confirmed session fits in one sentence. Pass the final sentence to `morning --post --coach-detail TEXT`. Attach `--coach-plan TEXT` only for an accepted session that still applies. Confirm `bridge.action=set_card` and the version. Report watch receipt, host execution and user-visible display only when each has its own evidence.

**Morning card waits for sleep.** For someone who usually records sleep (`sleep.recorded_prev_7` at least 4; an empty sleep history counts as 0), `brief.py` publishes no morning card until last night's sleep is in Garmin. Until then `morning --post` exits 10 `awaiting_sleep`, even with `--coach-detail`, and tells Wrist Bridge when to wake you again; end the run quietly. Meanwhile the watch shows its normal face, and a long-press adds a line asking the user to sync Garmin Connect and refreshes. Bridge sends `morning_awaiting_sleep` on the first wrist raise, a later look at the watch, a long-press refresh, a recheck time and once at local 18:00; follow [the morning sleep workflow](workflows/morning-sleep.md). From 5 minutes before local 18:00, `morning --post` exits 11 `sleep_missing` for them even if the sleep has arrived: there is no morning card that day. A bedtime job that runs while a usual wearer's sleep is missing exits 10, so after a scheduled or webhook morning run publishes the card or ends with `sleep_missing`, also follow **Bedtime card** in that workflow. Someone who rarely records sleep gets the card without sleep at once (see **Missing data**), at any hour, and so does everyone when the Wrist Bridge status has no `morning_wait` (a Bridge without the wait). `today_activities` lists workouts already finished today: advise only for the rest of the day and never prescribe a session that is already done. Failure example: "Run 8 km easy today" after the user's 8 km morning run.

## Optional coach workflow (when user wants a weekly plan)

1. **Inspect history:** run `python3 scripts/brief.py coach history --days 28` to read actual run volume, strength frequency, and recent sessions. Completion: exit 0 with `"status": "ready"`.
2. **Draft, validate and accept the plan.** For an existing plan, confirm which sessions the user wants to retain. For a new plan, use the history and ask only for missing goals, availability and constraints. Use optional local `start_time` (24-hour `HH:MM`) only for session times the user confirms. Two known times determine their order. The field does not schedule a notification. Write a separate private draft with `sessions[]` containing `date`, `sport` (`run`/`strength`/`cross`/`rest`), `intensity` (`rest`/`easy`/`moderate`/`quality`), `title`, and either `watch_plan` (`<= 72` printable UTF-8 BMP chars) or structured `steps` plus optional `easy_fallback`. Run `python3 scripts/brief.py coach validate --plan <draft-path>`. Show the dated sessions, invite edits and revalidate changes. Only after explicit acceptance, save that version to the active plan path and set `GARMIN_COACH_PLAN`. Completion: the user accepted the displayed version and validation returned `"valid": true` (checks plan structure and watch text limits).
3. **When revising a plan:** run `python3 scripts/brief.py coach reconcile --plan "$GARMIN_COACH_PLAN"` to compare planned vs actual sessions. Routine weekly reviews remain deferred. Completion: exit 0 with `"kind": "coach_reconcile"`.
4. **Selected watch services.** Use the morning publishing sequence above with the approved plan. For an enabled workout service, after a saved activity follow **Processing synced activities**. Count a session as completed only when the recorded workout can be matched. If several activities could fit, leave the assignment for review. Completion: verify the morning `bridge.card.plan` or the separate activity response. A successful watch post needs no additional long chat summary.

## Daily journal (chat only)

Use the journal only in a relevant ongoing conversation, including when watch or Garmin readings are absent. Keep questions off the watch. The bank is `journal/library.json`. The user's set is `journal.json` in the agent's persistent workspace (set `GARMIN_BRIEF_JOURNAL`); set `GARMIN_BRIEF_JOURNAL_LOG` to a persistent private path for answers. Verify the next process can read it. An existing log beside the personal file is also supported. Without a set file, `journal` commands use the library's five defaults.

1. **Build the set with the user:** run `journal library` and pick up to `max_questions` (default 5; set up to 10 only when the user asks for more). `symptoms` always stays. Prefer what the watch cannot measure and what varies for this user; skip what Garmin records (training load, steps). Keep the meaning of `symptoms=none` when rewording its label. Reword prompts and options to the user's habits and set `usual` to the options that match an ordinary day; start from `journal/example-personal.json`. Completion: `journal validate` exits 0.
   Failure example: a yes/no prompt such as "coffee more or later than usual?" that the user cannot answer; use concrete options such as clock-time bands.
2. **Continue relevant questions:** run `journal today` to see pending questions. For a past set use its original `--date <for_date>`. Ask only those useful now and omit anything already answered in this conversation. Exit 11 means the set is answered. Missing answers are unknown, not negative or normal. Today does not wait for answers.
3. **Record:** run `journal record --date <for_date> --set-digest <set_digest> --answer id=value ...` for explicit answers. Use the original `for_date` anchor on a later answer or correction: `previous_day` describes that date, while `morning` describes the following morning. Preserve each question's `period` and `observation_date`. Completion: `status` is `recorded`. Apply the safety rule below when `symptom_reported` is true. Weekly review is outside this workflow.

## Card & message writing rules

- **Watch card encoding and limits:** Bridge enforces `422` on printable UTF-8 BMP text (no newlines, control characters, or emoji), `headline <= 18` (ASCII letters uppercased), `sub <= 26`, `plan <= 72` (optional), `detail <= 120`, the compact UTF-8 watch sync payload within `max_sync_response_bytes` of `bridge/contracts/limits.json`, and `expires_at <= now + 18h`. When a long `plan` would exceed that size, `brief.py` shortens it to end in "…" or drops it and reports `bridge.plan_fit`; quote the plan from `bridge.card`. Omit `notify`. Match `watch_lang` from `GET /v1/agent/status` (`zht` Traditional Chinese, `zhs` Simplified Chinese, otherwise English).
- Follow [the watch copy guide](COPY_AND_TYPOGRAPHY_SPEC.md) for numbers and units.
- **Morning recovery and plan.** Write one natural recommendation for today. Use the available recovery evidence from last night and yesterday and, when there is a plan, work the session into that advice. For example, “You slept an hour less after yesterday’s long run, so keep today’s planned jog easy.” Preserve the detail available in recovery-only mode. Leave missing measurements out. The optional `plan` field can hold workout specifics; let `detail` read naturally without requiring the user to assemble two fragments.
- **After exercise.** Distinguish the recorded activity from the original plan. Use **Processing synced activities** for the coach's sentence. Where no session matches, use the actual workout as the starting point; the original plan cannot establish what the user did.
- **Observations, never diagnoses:** state measured values vs the user's own range; identify an Agent estimate as such when explaining it in chat. Failure example: "HRV is 58 so you are getting sick (recovery 42%)"; write "HRV 58, below your 65-85 range".
- **Safety red flags:** when the user reports pain, illness, chest pain, or dizziness, apply the hold above, discuss the concern privately and suggest medical advice as appropriate. Failure example: "your HRV is normal, so the chest pain is nothing".
- **Missing data:** omit `spo2_avg_sleep` when null (failure example: reporting "SpO2 0%" when unmeasured), and qualify the advice using the available evidence. When `overnight_upload_pending` is true, Body Battery and today's resting heart rate are null: leave them and sleep out of the sentence without guessing why sleep is missing. For example, with no overnight readings, refer to the user's stated recovery or confirmed activity without asserting they slept well.
- **Chat-only messages:** lead with status then numbers in the user's language in four short lines or fewer; when an update is pending, use “Syncing” (同步中). Offer more detail about a failed operation when the user asks.

## Verify

Run `python3 -m unittest discover -s tests` after changing `scripts/brief.py` or its coach or journal modules. All tests use synthetic data and fixtures (`GARMIN_BRIEF_FIXTURE`) with no network or account required; verification passes when exit code is 0.

## Limits

- Garmin's Personal API is read-only and strictly for personal access to one's own data. It cannot write workouts into Garmin Connect calendar; PacePal displays today's adapted workout on the watch face and long-press bubble. Each user runs with their own key in their own agent. Failure example: configuring a friend's key in your agent.
- Garmin data appears only after the device syncs to Garmin Connect.
- Personal API does not expose skin temperature, Training Readiness, or Health Status; SpO2 appears only when measured.
