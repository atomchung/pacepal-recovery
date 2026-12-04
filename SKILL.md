---
name: pacepal-recovery
description: Set up or resume personal Garmin recovery summaries in chat or on the PacePal watch face. Use for a first reading, morning briefs, bedtime reminders, post-workout reviews, private daily journal questions, service status, or an optional weekly plan adapted to recovery.
---

# Garmin recovery brief

`scripts/brief.py` and `scripts/coach.py` read the user's own Garmin Personal API data and print JSON facts. Without a plan file, `--post` delivers pure recovery direction (`push` / `easy` / `rest` / `bedtime`); with an optional `plan.json` in the agent's persistent workspace, `--post` adapts today's workout to recovery and attaches a concise `plan` line to the PacePal long-press bubble so the whole daily check happens on the watch.

## Start or resume from the guide

Use the language and delivery channel the user chose. Open the complete project in their private workspace. Check that the scripts can run with `python3 scripts/brief.py --help` (Python 3.9+). Locate the host’s private secret field or private key-file location. Confirm outbound Garmin access with the key check below. For watch delivery also check access to the user's Wrist Bridge. If the repo is inaccessible, ask for the authorized package before guiding the user to enter credentials. A host that can only read links can explain setup but cannot run this assistant.

Read the user's request, private setup note and `python3 scripts/brief.py services status` first. For ongoing service, inspect the current host jobs, including on older installations without a saved selection. A request for one summary goes straight to the Garmin check and preview.

Ask for missing choices together: morning, bedtime, after each workout, private questions or plan, destination and local timing. Use the services already named. Offer a timetable and the host's trigger together if these still need agreement. For two separately saved workouts, include same-day catch-up in the proposed arrangement; the second event can fall within the Bridge cooldown.

Save the complete agreed selection once, e.g. `python3 scripts/brief.py services select morning bedtime activity --channel watch --tz Asia/Taipei`. Keep previous choices outside the requested change. This saves preferences only. In the user's private workspace, retain the next unfinished step and host job IDs. Keep credentials, codes, health readings and answers out of this note. Continue with the connections and jobs below.

### 1. Connect the assistant

- **Delivery in chat (from either entry).** Skip Bridge and the watch face. Set the user's timezone and verify Garmin, then deliver the private preview below. Stop here if the user only wants one summary.
- **Delivery to the watch (from either entry).** For an existing pairing, run `python3 scripts/brief.py watch-status` first. Report `paired`, the last reported version and sync time. If the watch has yet to report its version, leave it pending. For a new pairing, first confirm Agent Mode is available on the installed face. Follow the pairing steps in the [English guide](README.en.md) or [繁體中文指南](README.md). If the user started on the website, add watch delivery only when requested. On an installation without Agent Mode offer the chat path. Verify Garmin independently. For a new pairing, or an explicitly requested test on an existing watch, use `python3 scripts/brief.py check --bridge` once. It writes a 40-minute test card to the day slot. A positive `test_card_ver` confirms Bridge acceptance. Record watch receipt only after the user sees SETUP OK or 連線成功 and can open the card.
- **Garmin.** Set `GARMIN_BRIEF_TZ` to the user's timezone. Guide the user to [Garmin Connect key settings](https://connect.garmin.com/app/settings/personalApiToken). Have them enter the key in their host's Secrets as `GARMIN_PERSONAL_API_KEY` or directly into a local mode-600 `~/.config/garmin/connect-personal-api-key`. Run `python3 scripts/brief.py check`. Require `key_verified: true` for a live key. Fixture checks do not produce this receipt. Give one private input instruction, e.g. “把金鑰存進 Secrets 的 GARMIN_PERSONAL_API_KEY，存好告訴我。” A pasted key in this conversation exposes it. If exposed, advise replacing the affected credential: revoke and replace an exposed Garmin key, or re-pair a watch whose Bridge token was exposed.

For a requested private reading, run `python3 scripts/brief.py morning --preview`. Report the date and available sleep duration, overnight HRV and resting heart rate in the user's language. Label missing readings. If all are missing, report that and invite context. Suggest syncing and retrying when the user wore the device and knows its upload is pending. The preview leaves the daily send marker untouched.

### 2. Agree on the daily questions

For ongoing journal service, follow **Daily journal** below to save the confirmed personal questions and validate the set. Read back its prompts, options and usual answers. Wire the morning question and reply handler to the same private set and persistent answer log. The first summary can arrive before any answers.

### 3. Confirm the plan and delivery

Use the agreed plan choice: recovery only, an existing plan, or a new plan. Recovery only skips plan creation. For either plan path, use **Optional coach workflow** below. Carry the agreed services, channel, times and timezone into the host jobs. Offer on-demand operation if the host cannot schedule or deliver while idle. Enable automatic service only after the user accepts the arrangement. Use the **Schedule** section to verify jobs, then tell the user the next local delivery time, what they will receive, and how to ask the assistant to edit or pause it. On pause, remove that service from shared jobs, disable its dedicated jobs and cancel its pending follow-ups. Read back the paused service and the other services sharing its jobs. Preserve the pairing.

### Check enabled services

For “what is enabled?”, read the host's current PacePal jobs for this user. On Grok use Routines; on Dot use Scheduled and Activity. Match each job's actual instructions to its service. Use `services status --jobs -` with a JSON array on stdin containing one row per job and service, for example `[{"id":"morning-1","service":"morning","channel":"watch","trigger":"schedule","enabled":true,"next_run":"2030-01-02T07:15:00+08:00"}]`. Use the actual host ID, channel, enabled flag and next run. An event job has `trigger: "webhook"` and no next time. Give the user the enabled services, next local deliveries and any missing or paused jobs. If listing is unavailable, omit `--jobs`; `host_jobs: null` means unknown. An empty verified list means no observed jobs. For watch delivery, `watch-status --receipts` adds Bridge card versions, reported views and per-date workout counts. Confirm the user actually saw the first card separately.

## Commands

| Command | Prints on exit 0 |
| --- | --- |
| `python3 scripts/brief.py watch-status [--tz Asia/Taipei]` | `paired`, last reported `app_version`, `last_sync_at` and `last_sync_local`; reads Bridge status without sending a card |
| `python3 scripts/brief.py pair --code CODE [--bridge-url URL]` | `status` is `paired`; claims the 8-character watch code via `POST /v1/pair/claim` and saves the token silently to `~/.config/garmin/wrist-bridge-token` (mode 600) |
| `python3 scripts/brief.py morning [--plan FILE] [--post]` | `status` is `ready` (facts, coverage, yesterday's activities, and `today_plan` when a plan matches today) or `not_synced` (after cutoff) |
| `python3 scripts/brief.py bedtime [--post]` | `status` is `due` with `in_bed_by`, `remind_at`, `usual_sleep_start`, and habit deltas |
| `python3 scripts/brief.py activity [--plan FILE] [--post]` | `status` is `ready` with one synced activity and `remaining_activities`; when a plan match is confirmed, also `planned_session` |
| `python3 scripts/brief.py activity --post --preview` | read-only preview for coaching the selected `activity.id`; `morning_context` can be null |
| `python3 scripts/brief.py activity --post --activity-id ID --coach-detail TEXT` | publishes a card for that recorded activity with the reviewed coaching sentence |
| `python3 scripts/brief.py coach history [--days 28]` | `status` is `ready` with rolling 7-day run km, strength counts, load, volume delta, and recent activities |
| `python3 scripts/brief.py coach reconcile --plan FILE [--days 14]` | `status` is `ready` with a status per planned session (`completed`, `missed`, `rest_honored`, `trained_on_rest`, `pending_today`, `upcoming`, or `needs_review`). Unmatched records are listed in `unplanned` |
| `python3 scripts/brief.py coach validate --plan FILE` | `status` is `ok` with validated sessions and rendered `<= 72`-char `watch_plan` previews (offline; exits 2 on guardrail violations) |
| `python3 scripts/brief.py fallback --slot morning\|bedtime [--min-shown-min N] [--all-states] [--dry-run \| --ack-ver N] [--text]` | `status` is `due` with unread card fields (`headline`, `sub`, `plan`, `detail`) and `reason` (`unseen_on_watch` or `watch_not_synced_since_show`), after atomically marking `fallback_sent_at` on Bridge (unless `--dry-run`) |
| `python3 scripts/brief.py journal library [--lang zht\|en]` | the question bank (`journal/library.json`) with ids, options, and default `usual` values |
| `python3 scripts/brief.py journal validate [--journal FILE]` | `status` is `ok` for the personal set (exits 2 naming the configuration problem) |
| `python3 scripts/brief.py journal today [--journal FILE] [--force]` | `status` is `ask` with `for_date` (yesterday) and today's questions; exit 11 when all current questions for that date are answered |
| `python3 scripts/brief.py journal record [--date D] [--set-digest HASH] --answer id=value ... [--note TEXT]` | `status` is `recorded` with `unanswered`, `corrected`, and `symptom_reported` |
| `python3 scripts/brief.py journal review [--days 90]` | per question `usual_days`, `unusual_days`, `comparable` (5 of each), and `no_variance` (last 14 answers all one side) |
| `python3 scripts/brief.py check [--bridge]` | key source, timezone, and (with `--bridge`) watch sync status, `watch_lang`, expected delivery wait, and 40-minute setup test card |

Options:
- `--post`: stateless cloud mode (no local `sent.json`); checks `GET /v1/agent/status` before calling Garmin and writes a rule card or check-in to Wrist Bridge.
- `--lang en|zht|zhs` (or env `GARMIN_BRIEF_LANG`): override watch card language. When omitted in `--post` / `check --bridge` mode, `brief.py` follows `watch_lang` reported by PacePal (`zht` -> Traditional Chinese, `zhs` -> Simplified Chinese, `eng`/`other`/missing -> English fallback).
- `--plan FILE` (or env `GARMIN_COACH_PLAN`): optional `plan.json` in the agent's workspace. Omit (or leave the env path absent) for pure recovery mode; when present and matching today's date, `morning --post` attaches `plan` (`<= 72` chars) and uses a 16-hour TTL so evening long-press on PacePal still recalls today's workout and recovery verdict until the user trains.
- `morning --cutoff HH:MM`: report `not_synced` (and post `SYNC WATCH` card in `--post` mode) after this local time (default `11:00`).
- `bedtime --wake HH:MM`, `--buffer N`, `--lead N`: planned wake time (default Garmin optimal window end), fall-asleep buffer (default 30m), personal reminder lead time (default 60m before tonight’s estimated in-bed time). With `--post`, `--workout-quiet N` ends workout cards N minutes before that reminder (default 60). Use the person’s preferred intervals when supplied and keep the same options on evening recalculation.
- `fallback --slot morning|bedtime`, `--min-shown-min N`, `--all-states`, `--dry-run`, `--ack-ver N`: queries only Wrist Bridge (no Garmin API call), waits for the sync guard window (default 35m for `bedtime`, 80m for `morning`), skips seen/dismissed/actioned/expired/already-sent cards, and restricts `morning` to `rest` cards unless `--all-states` is set. Use `--dry-run` for non-destructive checks, or run `--dry-run` first and then `--ack-ver N` after phone delivery succeeds.
- `--text`: print short Traditional Chinese text instead of JSON (chat-only schedulers without an LLM).
- `--force`: explicitly refresh a completed slot when required, such as the evening bedtime recalculation. For activity processing, use the normal command and its delivery receipts.

| Exit | Meaning | What to do |
| --- | --- | --- |
| 0 | Facts printed (Bridge updated with `--post`, or unread fallback acknowledged) | Review facts; refine or quiet card / send phone message |
| 10 | Not ready yet (or inside fallback sync guard window) | Stop; wait for next scheduled run |
| 11 | Already done, already seen on watch, skipped state, expired, or fallback already sent | Stop; stay silent |
| 2 | Configuration error | Fix env vars or flags named in JSON `reason` |
| 3 | Garmin or Bridge refused credentials | Ask user to recreate key or re-pair watch; pause jobs |
| 4 | Rate limit (`429`) | Stop for today |
| 5 | Network or 5xx error | Stop; next scheduled run retries |

## Schedule

### Watch-face mode (`--post`, cloud agent)

Before each morning run, read the user’s current training context, including any unresolved symptoms reported in chat or journal. When pain, illness, chest pain, or dizziness is reported, or the scheduler cannot access that context, execute `morning --post --hold` instead of posting a training recommendation. The same command withdraws a morning card if a safety concern arrives later. Verify status `held` and address the concern privately. Use the generic hold command for the Bridge. A check-in reason such as “chest pain yesterday” would disclose a private symptom.

Use only the selected services and agreed times. The following example combines morning and bedtime in five short runs. For morning only omit bedtime and its fallback. For bedtime only schedule the bedtime calculation, refresh and agreed fallback without a morning card. All times below are local times in `GARMIN_BRIEF_TZ`; convert to the scheduler's timezone:
- **Morning (3 runs):** `07:15`, `08:45`, `10:15` (pass `--cutoff 10:00` on the `10:15` run so an unsynced watch gets `SYNC WATCH`) — apply the context check above, then run `python3 scripts/brief.py morning --post` when cleared. If `morning --post` exits 11, use the two-step delivery below for `morning`. If bedtime service is selected and the morning check did not exit 3 or 4, run `python3 scripts/brief.py bedtime --post` in the same session (after `06:00`, it schedules tonight's card ahead via `show_at` and outputs `bridge.fallback_after`).
- **Evening (1 run):** `19:00` — run `python3 scripts/brief.py bedtime --post --force` to refresh tonight's bedtime card with daytime activity load.
- **Night unread fallback (1 run):** after each successful bedtime post, set or replace tonight’s single fallback job at `bridge.fallback_after_ts`. If that time has passed, check now. Cancel the job if the check would fall at or after `bridge.card.expires_at`. Use the two-step delivery below for `bedtime` and stay silent on exit 10 or 11.
- **Optional post-workout.** If the user requests workout feedback, choose a delivery mode under **Waking the coach**.

Read back the identifiers, enabled state, delivery channel, and next run from the host scheduler. A proposed schedule is still pending. Verify each selected job’s timezone and next run. For an authorized first delivery, check the selected commands for exit 0, 10 or 11 and report the actual outcome.

### Chat-only mode (without `--post`)

Keep the state directory persistent between runs (`GARMIN_BRIEF_STATE_DIR` or the default under HOME) and serialize the jobs. This preserves the sent markers that suppress duplicate reminders.

- Morning: every 15 minutes from `06:30` to `11:00`, run `morning`; deliver only on exit 0.
- Bedtime: every 15 minutes from `20:00` to `01:00`, run `bedtime`; deliver only on exit 0.

Read back each selected job, delivery channel and next local run from the host scheduler. Confirm they use the selected timezone. For a requested first chat delivery, report the selected command’s actual outcome. Deliver any due chat message from that run so its sent marker corresponds to a real delivery attempt.

### Waking the coach

Offer workout reviews on request first. For automatic reviews, use the agreed trigger. For a paired Grok watch use its native webhook. For Garmin-to-chat without a paired sender, use host polling. On Dot use an agreed polling schedule in Scheduled and verify its next run. Check Activity after it fires. Verify that the host can run the Garmin preview. A watch-triggered routine or watch-card delivery also requires a paired Bridge.

- **Webhook.** Configure a host routine to run **Processing synced activities** when the JSON body has `reason == "activity_completed"`. If `watch-status` reports an existing registration, identify the enabled host routine before changing anything. Reuse a matching routine. Replacing an unrecognized registration needs the user’s choice. For a new Grok Bot routine, get its webhook URL and bearer key in its trigger settings. Store the URL in `PACEPAL_WAKE_URL` and the full authorization value in `PACEPAL_WAKE_AUTHORIZATION` using the host's private secret settings. Run `python3 scripts/brief.py wake register` once. Confirm `webhook_configured: true` with `python3 scripts/brief.py watch-status`. Use `wake remove` to disconnect this routine from the Bridge.
- **Schedule.** If the host only supports scheduled runs, agree on a cadence with the user and read back the enabled job and next local run. Without either trigger, run the review when the user asks.
- **Acceptance.** For webhook triggers match the Bridge delivery time and HTTP result from `watch-status` to the host run. An older Bridge may omit the receipt. For polling, match the scheduled time to the actual host run. For watch delivery verify the card version and read it on the watch; for chat delivery verify the private message receipt. A Grok filter can skip execution even when the request returns HTTP 200.

### Processing synced activities

**Watch.** On the activity-completed trigger, use `python3 scripts/brief.py activity --post --preview` first. Read the actual activity, available same-day morning context, confirmed plan match and any remaining session identified in the preview. Preserve the morning's intensity reduction or rest decision. Without evidence of the order, describe the other session as planned for today. Omit a scheduled next session once its start time has passed. Check the user's latest private feedback if available. Compose one natural sentence that helps them decide what to do next. For strength before a planned run, judge whether a break or a lighter run is warranted from today's evidence. Give a rough range only when supported. If the observations support a condition but not a duration, say when to reassess. If the context is insufficient, report the recorded workout. Keep private symptom details out of watch copy.

Publish the reviewed activity with `python3 scripts/brief.py activity --post --activity-id ID --coach-detail TEXT`. Use the ID from that preview and pass the sentence as one argument (1–120 printable BMP characters, no line break). If the requested ID is unavailable (exit 10) or already delivered (exit 11), stop that publish attempt. A caller publishing without coach copy produces a factual record. Confirm Bridge acceptance from the resulting version. Check `bridge.per_activity` on the response: only `true` confirms this Bridge supports separate receipts for multiple activities that day. A Bridge without per-activity receipts supports one daily recap.

**Chat.** Run `python3 scripts/brief.py activity --preview` without `--post`. Send the review in the selected private chat using the date and activity ID as its delivery key. After confirmed delivery, run `activity --activity-id ID` to mark that record in local state. A failed send leaves it pending. Serialize workers and use the host’s delivery receipt to resolve an uncertain send before retrying.

After a successful post or chat acknowledgment, read its `remaining_activities`. If positive, start the next activity with a fresh preview in the same channel. Serialize the runs and omit `--force`. On exit 10 or 11 end the current run silently. This count is the backlog of synced records awaiting delivery, not the number of workouts the user has left to do. Zero describes only this check. When `activities_complete` is false, report incomplete coverage if discussing remaining workouts. The watch has one day slot. If several cards arrive before the next watch sync, only the last posted card may be visible.

**When Garmin data arrives late.** A watch event can precede the Garmin record. The event has no activity ID. A preview may return 10 (nothing available), 11 (already handled), or an earlier workout. After handling the available records for a fresh event, schedule one more preview about 10 minutes later that same local day if the user enabled automatic follow-up and the host supports a one-time job. Keep at most one pending follow-up per user and verify its next run. After the follow-up, read back the scheduler and verify it created no successor. For automatic reviews after each save, run the agreed periodic catch-up throughout the user’s workout window, including a last same-day check. On each scheduled run drain all currently visible activities. Verify that job separately; a single delayed check can finish before the second save. A later catch-up can also find a second save within the Bridge's 30-minute wake limit. A manual review remains available that day.

## Per-run execution order (watch-face mode)

1. **Apply the morning context check above before any training card.** For eligible morning and bedtime slots, execute `python3 scripts/brief.py <slot> --post`. For post-workout requests, start with the activity preview in **Processing synced activities**. On a morning exit 11, use the two-step delivery below for `morning`. Exit 10 or 11 ends only that slot; during morning runs execute `bedtime --post` only if bedtime service is enabled and neither exit 3 nor 4 occurred. Completion: each slot finishes with exit 0 (facts JSON printed and Bridge updated), 10, or 11.
2. **Review facts with user context:** read the printed JSON (`hint`, `coverage`, `sleep`, `hrv`, `resting_hr`, `respiration`, `yesterday_activities`, bedtime habit deltas) together with any notes the user shared. Completion: the slot result matches the decision to keep, refine, or clear its card.
3. **Refine or quiet (optional):** if user context warrants better copy or silence, call `set_watch_card` (`PUT /v1/agent/cards/{slot}`) to overwrite the same slot (Bridge enforces `notify.id == <for_date>-<slot>` with `422` so the watch never double-notifies) or `clear_watch_card` (`DELETE /v1/agent/cards/{slot}`) to stay quiet. Completion: HTTP `200` with updated card `ver` or `cleared: true`.
4. **Confirm delivery:** skip this step for read-only previews and exits 10 or 11; a completed delivery ends with a written card, a cleared slot, or a `check_in` (`quiet` / `not_synced` / `error`) so the watch distinguishes silence from an offline agent; confirm via `GET /v1/agent/status` (`agent_seen_at` updated).
5. **Two-step fallback delivery:** serialize delivery per slot. Run `python3 scripts/brief.py fallback --slot SLOT --dry-run`. On exit 0 send the reminder using the returned slot and version as a delivery deduplication key where supported. Only after successful delivery run `python3 scripts/brief.py fallback --slot SLOT --ack-ver N` with that version. If delivery fails, leave it eligible to retry. Exit 10 or 11 ends silently.

## Optional coach workflow (when user wants a weekly plan)

1. **Inspect history:** run `python3 scripts/brief.py coach history --days 28` to read actual run volume, strength frequency, and recent sessions. Completion: exit 0 with `"status": "ready"`.
2. **Draft, validate and accept the plan.** For an existing plan, confirm which sessions the user wants to retain. For a new plan, use the history and ask only for missing goals, availability and constraints. Use optional local `start_time` (24-hour `HH:MM`) only for session times the user confirms. Two known times determine their order. The field does not schedule a notification. Write a separate private draft with `sessions[]` containing `date`, `sport` (`run`/`strength`/`cross`/`rest`), `intensity` (`rest`/`easy`/`moderate`/`quality`), `title`, and either `watch_plan` (`<= 72` printable UTF-8 BMP chars) or structured `steps` plus optional `easy_fallback`. Run `python3 scripts/brief.py coach validate --plan <draft-path>`. Show the dated sessions, invite edits and revalidate changes. Only after explicit acceptance, save that version to the active plan path and set `GARMIN_COACH_PLAN`. Completion: the user accepted the displayed version and validation returned `"valid": true` (enforces no back-to-back quality runs, max 3 quality sessions per 7 days, recovery day floor, and watch text limits).
3. **Weekly review:** run `python3 scripts/brief.py coach reconcile --plan "$GARMIN_COACH_PLAN"` to compare planned vs actual sessions before drafting next week. Completion: exit 0 with `"kind": "coach_reconcile"`.
4. **Selected watch services.** For an enabled morning service use the approved plan for `morning --post`. The morning card contains today's recovery decision and plan. For an enabled workout service, after a saved activity follow **Processing synced activities**. Count a session as completed only when the recorded workout can be matched. If several activities could fit, leave the assignment for review. Completion: verify the morning `bridge.card.plan` or the separate activity response. A successful watch post needs no additional long chat summary.

## Daily journal (chat only)

Ask the journal in chat at the user's chosen morning time, including days without a watch card or Garmin readings. Keep questions off the watch. The bank is `journal/library.json`. The user's set is `journal.json` in the agent's persistent workspace (set `GARMIN_BRIEF_JOURNAL`); keep answers in a persistent log via `GARMIN_BRIEF_JOURNAL_LOG`. The default is the state directory. An existing log beside the personal file is also supported. Without a set file, `journal` commands use the library's five defaults.

1. **Build the set with the user:** run `journal library` and pick up to `max_questions` (default 5; set up to 10 only when the user asks for more). `symptoms` always stays. Prefer what the watch cannot measure and what varies for this user; skip what Garmin records (training load, steps). Keep the meaning of `symptoms=none` when rewording its label. Reword prompts and options to the user's habits and set `usual` to the options that match an ordinary day; start from `journal/example-personal.json`. Completion: `journal validate` exits 0.
   Failure example: a yes/no prompt such as "coffee more or later than usual?" that the user cannot answer; use concrete options such as clock-time bands.
2. **Ask each morning:** run `journal today` at the agreed time independently of the morning brief. On exit 11 the set is answered. On exit 0 use only the returned pending questions, options and observation dates. For automatic delivery, use one private chat message per local morning with a delivery deduplication key scoped to the user, journal, and `asked_on`. Count a send only after the host confirms delivery. If the host cannot safely retry a send, offer the questions when the user returns to chat. For a resumed conversation run `journal today` again to find the remaining answers.
3. **Record:** run `journal record --date <for_date> --set-digest <set_digest> --answer id=value ...` with the user's choices and any note. Completion: `status` is `recorded`. When `symptom_reported` is true, apply the safety red-flag rule below.
4. **Weekly review:** run `journal review`. Use each group's `metric_mornings` to match the user's morning Garmin readings by local date. For `period: morning`, the answer describes that same morning. For `previous_day`, it describes the day before. Compare a metric only with five measured mornings in each group after excluding missing values, and describe an association. Failure example: "alcohol lowered your HRV"; write "on the 6 mornings after drinking, HRV averaged 8 lower than on the 9 mornings without". For optional questions with `no_variance: true`, offer to replace the question. Report the two measured counts and averages, or state which group lacks data. Change the set by editing `journal.json` and running `journal validate`.

## Card & message writing rules

- **Watch card encoding and limits:** Bridge enforces `422` on printable UTF-8 BMP text (no newlines, control characters, or emoji), `headline <= 18` (ASCII letters uppercased), `sub <= 26`, `plan <= 72` (optional), `detail <= 120`, `notify.title <= 20`, `notify.sub <= 30`, `notify.body <= 80`, compact UTF-8 sync payload `<= 768` bytes, and `expires_at <= now + 18h`. Match `watch_lang` from `GET /v1/agent/status` (`zht` Traditional Chinese, `zhs` Simplified Chinese, otherwise English).
- Follow [the watch copy guide](COPY_AND_TYPOGRAPHY_SPEC.md) for numbers and units.
- **Morning recovery and plan.** Write one natural recommendation for today. Use the available recovery evidence from last night and yesterday and, when there is a plan, work the session into that advice. For example, “You slept an hour less after yesterday’s long run, so keep today’s planned jog easy.” Preserve the detail available in recovery-only mode. Leave missing measurements out. The optional `plan` field can hold workout specifics; let `detail` read naturally without requiring the user to assemble two fragments.
- **After exercise.** Distinguish the recorded activity from the original plan. Use **Processing synced activities** for the coach's sentence. Where no session matches, use the actual workout as the starting point; the original plan cannot establish what the user did.
- **Guardrails before saving plans:** never bypass `coach validate` when writing or editing `plan.json` (enforced by exit code 2 on consecutive quality runs, >3 quality/week, or invalid watch plans).
- **Observations, never diagnoses:** state measured values vs the user's own range; never diagnose illness or present `hint.level` as a percentage score. Failure example: "HRV is 58 so you are getting sick (recovery 42%)"; write "HRV 58, below your 65-85 range".
- **Safety red flags:** when the user reports pain, illness, chest pain, or dizziness, never send `push` and never reassure them with normal metrics; suggest consulting a doctor. Failure example: "your HRV is normal, so the chest pain is nothing".
- **Missing data:** omit `spo2_avg_sleep` when null (failure example: reporting "SpO2 0%" when unmeasured), and when `hint.level` is `unknown` send no intensity card (`brief.py --post` sends `check_in` `quiet`).
- **Chat-only messages:** lead with status then numbers in the user's language in four short lines or fewer; for `not_synced`, suggest keeping the watch near the phone with Garmin Connect open.

## Verify

Run `python3 -m unittest discover -s tests` after changing `scripts/brief.py` or its coach or journal modules. All tests use synthetic data and fixtures (`GARMIN_BRIEF_FIXTURE`) with no network or account required; verification passes when exit code is 0.

## Limits

- Garmin's Personal API is read-only and strictly for personal access to one's own data. It cannot write workouts into Garmin Connect calendar; PacePal displays today's adapted workout on the watch face and long-press bubble. Each user runs with their own key in their own agent. Failure example: configuring a friend's key in your agent.
- Garmin data appears only after the device syncs to Garmin Connect.
- Personal API does not expose skin temperature, Training Readiness, or Health Status; SpO2 appears only when measured.
