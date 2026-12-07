---
name: pacepal-recovery
description: Set up or resume personal Garmin recovery summaries in chat or on the PacePal watch face. Use for a first reading, morning briefs, bedtime cards, post-workout reviews, private daily journal questions, service status, or an optional weekly plan adapted to recovery.
---

# Garmin recovery brief

Use `scripts/brief.py` to read dated Garmin facts. Write the day's recommendation using the user's private context and any accepted Recovery plan. Use the person's chosen chat or watch channel.

## Start or resume from the guide

Use the language and delivery channel the user chose. Open the complete project in their private workspace. Check that the scripts can run with `python3 scripts/brief.py --help` (Python 3.9+). Locate the host’s private secret field or private key-file location. Confirm outbound Garmin access with the key check below. For watch delivery also check access to the user's Wrist Bridge. If the repo is inaccessible, ask for the authorized package before guiding the user to enter credentials. If the user is in a plain chat window without Python execution or private secret storage, explain in plain language that automatic Garmin reads require a personal assistant with Python and Secrets (such as Grok Bot or OpenAI Dot) before asking for any key.

Read the user's request, private setup note and `python3 scripts/brief.py services status` first. For ongoing service, inspect the current host jobs, including on older installations without a saved selection. Keep setup steps uninterrupted: for a chat-only request, verify Garmin and deliver the first full recovery summary; for a watch request, complete Garmin key verification and watch pairing back-to-back without inserting a long summary detour between them, then deliver the full recovery summary together with the first watch card.

For new ongoing use, start with the two default private morning questions (`symptoms` and `feel_today`) without requiring an upfront questionnaire interview. Offer to add habit questions later once the user wants them. Do not ask about a weekly plan or create one unless requested. An older generic watch setup message mentioning workouts does not select a plan. Ask only for missing connection or timing details for requested services. For two separately saved workouts, retain each activity identity; the second event can fall within the Bridge cooldown.

Save the complete agreed selection once, e.g. `python3 scripts/brief.py services select morning journal --channel watch --tz Asia/Taipei`. Keep previous choices outside the requested change. This saves preferences only. In the user's private workspace, retain the next unfinished step and host job IDs. Keep credentials, codes, health readings and answers out of this note. Continue with the connections and jobs below.

### 1. Connect Garmin and watch (no detour in between)

- **Step 1a — Garmin key (both paths).** Set `GARMIN_BRIEF_TZ` to the user's timezone. Guide the user to [Garmin Connect key settings](https://connect.garmin.com/app/settings/personalApiToken). Have them enter the key in their host's Secrets as `GARMIN_PERSONAL_API_KEY` or directly into a local mode-600 `~/.config/garmin/connect-personal-api-key`. Run `python3 scripts/brief.py check`. Require `key_verified: true` for a live key. Fixture checks do not produce this receipt. Give one private input instruction, e.g. “把金鑰存進 Secrets 的 GARMIN_PERSONAL_API_KEY，存好告訴我。” The key must be readable on every later scheduled run, not only in this conversation; see **Keep credentials across runs** below. A pasted key in this conversation exposes it. If exposed, advise replacing the affected credential: revoke and replace an exposed Garmin key, or re-pair a watch whose Bridge token was exposed.
- **Step 1b — Watch pairing immediately next (watch path only).** Do not pause for a full recovery discussion before pairing; keep the user in setup until the watch is paired. For an existing pairing, run `python3 scripts/brief.py watch-status` first and report `paired`, last reported version and sync time. For a new pairing, confirm Agent Mode is available on the installed face and guide the user through the numbered Connect IQ PacePal Settings steps (enable Agent Mode, save, reopen settings, and paste the 8-character code into chat so you can run `python3 scripts/brief.py pair --code <CODE> --host <kind>`, where `<kind>` names this assistant: `dot`, `grok`, `claude`, `codex`, `chatgpt`, `gemini`, `openclaw`, `hermes` or `other`). `pair` saves the token and writes the setup card in the same run. Keep the token as described in **Keep credentials across runs** before ending setup; relay its `next_step` to the user in their language and wait for them to confirm SETUP OK or 連線成功 on the face. If `setup_card` is `failed`, run `python3 scripts/brief.py check --bridge` before anything else. If the face still shows the code or no card after a held-center sync, the watch never received its credential: have the user turn Agent Mode off and on and pair the new code. A rejected code (already used, expired or not found) also needs a fresh code from the same toggle; say so in the user's language instead of quoting the Bridge message. Offer the fallback Wrist Bridge `/p` web page only if this host cannot persist a local token file and must store `WRIST_BRIDGE_TOKEN` in Secrets. On an installation without Agent Mode offer the chat path. A positive `test_card_ver` confirms Bridge acceptance; record watch receipt only after the user confirms seeing the card.
- **Step 1c — Deliver the first full recovery summary.** Right after Garmin check (chat-only path) or right after pairing + test card (watch path), run `python3 scripts/brief.py morning --preview`. It returns full personal baselines (sleep duration vs. need, overnight HRV vs. personal balanced range, resting heart rate vs. 7-day average, Body Battery, yesterday's workouts, and 28-day activity mix) without consuming today's daily send marker. Give a concise, actionable recommendation for today in the user's language, labeling any missing readings without guessing why. Suggest syncing and retrying when the user wore the device and knows its upload is pending. Stop here if the user only wants one summary in chat.

#### Keep credentials across runs

Every later scheduled run must read the Garmin key and the Bridge token, so store them where that run can read them. A file that this run can read back proves nothing about the next run: some hosts start each run on a fresh machine with an empty home directory. Use what your host keeps between runs, such as its Secrets, persistent files or long-term memory. If it keeps only memory or the job's instructions, save both values there and, at the start of each run, put them back into `GARMIN_PERSONAL_API_KEY` and `WRIST_BRIDGE_TOKEN` before calling `brief.py`. Put `PACEPAL_AGENT_HOST=<kind>` (the same kind as `pair --host`) in each scheduled job's command so the setting does not depend on a file.

For watch delivery, the setup conversation can end after pairing, but report the service as working only after the first scheduled run reaches Wrist Bridge. In the next conversation after that run, confirm in the host's run log that `brief.py` exited 0, 10 or 11, or find that run's card date in `watch-status --receipts`. If that run exits 2 saying the token or key is missing, the storage did not survive; fix it, or ask the user to re-pair, before reporting the service as working.

### 2. Daily questions (start light)

For ongoing use unless the user declines questions, start with the library's two defaults (`symptoms` and `feel_today`) right away—no custom 5-question interview is required during first setup. Use **Daily journal** below whenever the user wants to add habit questions (caffeine, alcohol, late meals, etc.) or adjust wording. Use the same private set and persistent answer log when the user enters a relevant conversation. Do not schedule questions or proactive notifications. The first summary can arrive before any answers.

### 3. Confirm delivery

Keep any accepted plan. Only an explicit request to add or revise one starts the **Optional coach workflow** below. Offer on-demand operation and quiet card updates. Do not create proactive notification or journal jobs. Preserve the pairing. Verify the agreed service against the host jobs as described below. Report an unavailable job list as unknown.

### Check enabled services

For “what is enabled?”, read the host's current PacePal jobs for this user. On Grok use Routines; on Dot use Scheduled and Activity. Match each job's actual instructions to its service. Use `services status --jobs -` with a JSON array on stdin containing one row per job and service, for example `[{"id":"morning-1","service":"morning","channel":"watch","trigger":"schedule","enabled":true,"next_run":"2030-01-02T07:15:00+08:00"}]`. Use the actual host ID, channel, enabled flag and next run. An event job has `trigger: "webhook"` and no next time. Give the user the enabled services, next local deliveries and any missing or paused jobs. If listing is unavailable, omit `--jobs`; `host_jobs: null` means unknown. An empty verified list means no observed jobs. For watch delivery, `watch-status --receipts` adds Bridge card versions, reported views and per-date workout counts. Confirm the user actually saw the first card separately.

## Commands

| Command | Prints on exit 0 |
| --- | --- |
| `python3 scripts/brief.py watch-status [--tz Asia/Taipei]` | `paired`, last reported `app_version`, `last_sync_at` and `last_sync_local`; reads Bridge status without sending a card |
| `python3 scripts/brief.py pair --code CODE [--host KIND] [--bridge-url URL] [--tz TZ]` | `status` is `paired`; claims the 8-character watch code via `POST /v1/pair/claim`, saves the token silently to `~/.config/garmin/wrist-bridge-token` (mode 600) and `--host` to `~/.config/garmin/agent-host`, then writes the setup card (`setup_card`, `test_card_ver`, `next_step`, `token_persistence`) |
| `python3 scripts/brief.py morning --preview [--plan FILE]` | read-only personal baselines and accepted sessions for a chat assessment (`--full` is accepted as a compatibility alias). Use the published version when watch service is enabled. |
| `python3 scripts/brief.py morning --post [--plan FILE]` | `awaiting_agent` with dated evidence, or `published` with the existing assessment |
| `python3 scripts/brief.py morning --post --coach-detail TEXT [--state push\|easy\|rest] [--headline TEXT] [--sub TEXT] [--coach-plan TEXT] [--recovery-score N] [--target-load LOW HIGH]` | publishes the final recommendation with matching watch pose/tone and any confirmed session detail |
| `python3 scripts/brief.py bedtime [--post or --preview]` | `status` is `due` with `in_bed_by`, `remind_at`, `usual_sleep_start`, and habit deltas |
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
| `python3 scripts/brief.py check [--bridge]` | key source, timezone, and (with `--bridge`) watch sync status, `watch_lang`, expected delivery wait, and setup test card sized to cover the sync window |

Options:
- `--post`: stateless cloud mode (no local `sent.json`); checks `GET /v1/agent/status` before calling Garmin and records only the operation shown in `bridge.action`.
- `--lang en|zht|zhs` (or env `GARMIN_BRIEF_LANG`): override watch card language. When omitted in `--post` / `check --bridge` mode, `brief.py` follows `watch_lang` reported by PacePal (`zht` -> Traditional Chinese, `zhs` -> Simplified Chinese, `eng`/`other`/missing -> English fallback).
- `--plan FILE` (or `GARMIN_COACH_PLAN`): use the accepted Recovery plan. Check its date before attaching any session. An absent plan leaves recovery-only advice available.
- `PACEPAL_AGENT_HOST` (or the file `pair --host` saves): the assistant kind sent to Wrist Bridge in the User-Agent as `(agent=<kind>)`. When a run that already talks to Wrist Bridge (`pair`, `watch-status`, `wake`, `--post` or `check --bridge`) stops because the token or Garmin key is missing or refused, `brief.py` also sends Wrist Bridge an anonymous report with only the assistant kind, the failure kind and the client version, so the maintainer can see which hosts lose credentials. Set `PACEPAL_FAILURE_REPORT=0` to turn the report off.
- `bedtime --wake HH:MM`, `--buffer N`, `--lead N`: planned wake time (default Garmin optimal window end), fall-asleep buffer (default 30m), personal reminder lead time (default 60m before tonight’s estimated in-bed time). Leave workout-gap and phone fallback options unset.
- `--text`: print short Traditional Chinese text instead of JSON (chat-only schedulers without an LLM).
- `--force`: explicitly refresh a completed slot when required, such as the evening bedtime recalculation. For activity processing, use the normal command and its delivery receipts.

| Exit | Meaning | What to do |
| --- | --- | --- |
| 0 | Facts or disposition returned | Check `bridge.action` and version before reporting publication |
| 10 | Not ready yet | Stop; wait for next scheduled run |
| 11 | Already done, held, superseded or expired | End the scheduled run quietly. In a user-requested check, explain the returned result. |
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

**Watch.** Follow [the published post-workout workflow](workflows/post-workout.md) for both manual and automatic reviews. For a Git-backed routine, run `git pull --ff-only origin main` in the existing release checkout before opening the workflow. Require a clean tracked checkout and HEAD matching the fetched FETCH_HEAD before following the workflow. Stop before publishing if these checks or the update fail.

**Chat.** Run `python3 scripts/brief.py activity --preview` without `--post`. Send the review in the selected private chat using the date and activity ID as its delivery key. After confirmed delivery, run `activity --activity-id ID` to mark that record in local state. A failed send leaves it pending. Serialize workers and use the host’s delivery receipt to resolve an uncertain send before retrying.

After a confirmed chat acknowledgment, check `remaining_activities`. If positive, preview the next activity. Exit 10 leaves the activity pending. Exit 11 ends a duplicate attempt. If Garmin has not synced, review it when the athlete returns or an existing authorized catch-up runs.

## Per-run execution order (watch-face mode)

Read private context and relevant journal entries before interpreting the preview. For morning watch service, run `morning --post`. On `status=published`, finish a scheduled retry silently. For a user-requested check, return that version’s headline, target, sentence and plan. On `awaiting_agent`, review the dated evidence and draft one recommendation in the watch’s language. Garmin supplies measurements and personal ranges. You own the recovery assessment and today's load target. For an evidence-backed estimate, supply `--recovery-score N` (0–100) and/or `--target-load LOW HIGH` (Garmin activity-load units). Passing `--recovery-score` automatically maps the watch pose and tone (`>=67` `push`/green, `34–66` `easy`/warm sand, `<=33` `rest`/coral with window retention); pass `--state push|easy|rest` to override when subjective feedback or red flags call for a different direction, and optional `--headline` / `--sub` when omitting a score or load range. Without an accepted session, use `personal_training_load.recorded_days_by_activity` (distinct days per known activity in the dated 28-day baseline), yesterday's actuals and recovery to suggest one suitable activity or intensity in the detail. A null or empty mix cannot establish a habit. A suggestion creates no scheduled session, missed workout or next plan. Review the activity actually completed even if different. Use measured training days, coverage and current context. Omit each unsupported number. Explain the reason and how the confirmed session fits in one sentence. Pass the final sentence to `morning --post --coach-detail TEXT`. Attach `--coach-plan TEXT` only for an accepted session that still applies. Confirm `bridge.action=set_card` and the version. Report watch receipt, host execution and user-visible display only when each has its own evidence.

## Optional coach workflow (when user wants a weekly plan)

1. **Inspect history:** run `python3 scripts/brief.py coach history --days 28` to read actual run volume, strength frequency, and recent sessions. Completion: exit 0 with `"status": "ready"`.
2. **Draft, validate and accept the plan.** For an existing plan, confirm which sessions the user wants to retain. For a new plan, use the history and ask only for missing goals, availability and constraints. Use optional local `start_time` (24-hour `HH:MM`) only for session times the user confirms. Two known times determine their order. The field does not schedule a notification. Write a separate private draft with `sessions[]` containing `date`, `sport` (`run`/`strength`/`cross`/`rest`), `intensity` (`rest`/`easy`/`moderate`/`quality`), `title`, and either `watch_plan` (`<= 72` printable UTF-8 BMP chars) or structured `steps` plus optional `easy_fallback`. Run `python3 scripts/brief.py coach validate --plan <draft-path>`. Show the dated sessions, invite edits and revalidate changes. Only after explicit acceptance, save that version to the active plan path and set `GARMIN_COACH_PLAN`. Completion: the user accepted the displayed version and validation returned `"valid": true` (checks plan structure and watch text limits).
3. **When revising a plan:** run `python3 scripts/brief.py coach reconcile --plan "$GARMIN_COACH_PLAN"` to compare planned vs actual sessions. Routine weekly reviews remain deferred. Completion: exit 0 with `"kind": "coach_reconcile"`.
4. **Selected watch services.** Use the morning publishing sequence above with the approved plan. For an enabled workout service, after a saved activity follow **Processing synced activities**. Count a session as completed only when the recorded workout can be matched. If several activities could fit, leave the assignment for review. Completion: verify the morning `bridge.card.plan` or the separate activity response. A successful watch post needs no additional long chat summary.

## Daily journal (chat only)

Use the journal only in a relevant ongoing conversation, including when watch or Garmin readings are absent. Keep questions off the watch. The bank is `journal/library.json`. The user's set is `journal.json` in the agent's persistent workspace (set `GARMIN_BRIEF_JOURNAL`); set `GARMIN_BRIEF_JOURNAL_LOG` to a persistent private path for answers. Verify the next process can read it. An existing log beside the personal file is also supported. Without a set file, `journal` commands start with the library's two defaults (`symptoms` and `feel_today`).

1. **Expand the set when the user wants more:** run `journal library` and pick up to `max_questions` (default 5; set up to 10 only when the user asks for more). `symptoms` always stays. Prefer what the watch cannot measure and what varies for this user; skip what Garmin records (training load, steps). Keep the meaning of `symptoms=none` when rewording its label. Reword prompts and options to the user's habits and set `usual` to the options that match an ordinary day; start from `journal/example-personal.json`. Completion: `journal validate` exits 0.
   Failure example: a yes/no prompt such as "coffee more or later than usual?" that the user cannot answer; use concrete options such as clock-time bands.
2. **Continue relevant questions:** run `journal today` to see pending questions. For a past set use its original `--date <for_date>`. Ask only those useful now and omit anything already answered in this conversation. Exit 11 means the set is answered. Missing answers are unknown, not negative or normal. Today does not wait for answers.
3. **Record:** run `journal record --date <for_date> --set-digest <set_digest> --answer id=value ...` for explicit answers. Use the original `for_date` anchor on a later answer or correction: `previous_day` describes that date, while `morning` describes the following morning. Preserve each question's `period` and `observation_date`. Completion: `status` is `recorded`. Apply the safety rule below when `symptom_reported` is true. Weekly review is outside this workflow.

## Card & message writing rules

- **Watch card encoding and limits:** Bridge enforces `422` on printable UTF-8 BMP text (no newlines, control characters, or emoji), `headline <= 18` (ASCII letters uppercased), `sub <= 26`, `plan <= 72` (optional), `detail <= 120`, compact UTF-8 sync payload `<= 768` bytes, and `expires_at <= now + 18h`. Omit `notify`. Match `watch_lang` from `GET /v1/agent/status` (`zht` Traditional Chinese, `zhs` Simplified Chinese, otherwise English).
- Follow [the watch copy guide](COPY_AND_TYPOGRAPHY_SPEC.md) for numbers and units.
- **Morning recovery and plan.** Write one natural recommendation for today. Use the available recovery evidence from last night and yesterday and, when there is a plan, work the session into that advice. For example, “You slept an hour less after yesterday’s long run, so keep today’s planned jog easy.” Preserve the detail available in recovery-only mode. Leave missing measurements out. The optional `plan` field can hold workout specifics; let `detail` read naturally without requiring the user to assemble two fragments.
- **After exercise.** Distinguish the recorded activity from the original plan. Use **Processing synced activities** for the coach's sentence. Where no session matches, use the actual workout as the starting point; the original plan cannot establish what the user did.
- **Observations, never diagnoses:** state measured values vs the user's own range; identify an Agent estimate as such when explaining it in chat. Failure example: "HRV is 58 so you are getting sick (recovery 42%)"; write "HRV 58, below your 65-85 range".
- **Safety red flags:** when the user reports pain, illness, chest pain, or dizziness, apply the hold above, discuss the concern privately and suggest medical advice as appropriate. Failure example: "your HRV is normal, so the chest pain is nothing".
- **Missing data:** omit `spo2_avg_sleep` when null (failure example: reporting "SpO2 0%" when unmeasured), and qualify the advice using the available evidence. For example, with no overnight readings, refer to the user's stated recovery or confirmed activity without asserting they slept well.
- **Chat-only messages:** lead with status then numbers in the user's language in four short lines or fewer; when an update is pending, use “Syncing” (同步中). Offer more detail about a failed operation when the user asks.

## Verify

Run `python3 -m unittest discover -s tests` after changing `scripts/brief.py` or its coach or journal modules. All tests use synthetic data and fixtures (`GARMIN_BRIEF_FIXTURE`) with no network or account required; verification passes when exit code is 0.

## Limits

- Garmin's Personal API is read-only and strictly for personal access to one's own data. It cannot write workouts into Garmin Connect calendar; PacePal displays today's adapted workout on the watch face and long-press bubble. Each user runs with their own key in their own agent. Failure example: configuring a friend's key in your agent.
- Garmin data appears only after the device syncs to Garmin Connect.
- Personal API does not expose skin temperature, Training Readiness, or Health Status; SpO2 appears only when measured.
