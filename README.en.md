# PacePal Recovery

[繁體中文指南](https://github.com/atomchung/pacepal-recovery/blob/main/README.md)

Ask your own AI assistant how you slept and which recovery signals your Garmin recorded. You can read your first summary in chat with any device that syncs the relevant measurements to Garmin Connect. To see a short card or today's workout on your wrist, add a compatible PacePal watch face with Agent Mode. Journal answers stay in your private assistant workspace.

Garmin supplies measurements and personal baselines. Your assistant uses overnight recovery, your recorded training loads and how you feel to estimate a recovery score out of 100. It uses familiar activities from your history to suggest an activity and duration for today, shown on the morning card's second line. Unsupported numbers are omitted. Only private morning questions are personalized by default. Suggestions and workout reviews work without a plan. Choosing another sport does not count as a missed session. After pairing, asking in chat returns the published morning assessment. The bedtime card uses Garmin’s sleep need for tonight, including its history adjustment. Workout recaps use that same bedtime.

## Start or resume setup

The PacePal watch face works on its own as a walking companion. PacePal Recovery works in chat with Garmin data. Pair them when you want to read your assistant’s cards on your wrist.

| Where you start | Path to your first result |
| --- | --- |
| Find the assistant on the website | Copy the chat message below → open your private assistant → connect Garmin → read a dated summary in chat |
| Install the watch face from Connect IQ | [Install PacePal](https://apps.garmin.com/apps/096df627-5c78-428b-8eda-e6dec8f78f5b) → sync and select it → see the walking journey. For cards on an Agent Mode build → copy the start message from phone settings → pair and connect Garmin with the same assistant → confirm the first card after watch sync |

**Starting from the website or chat?** Copy this message:

> Follow the PacePal website guide and help me read my first Garmin recovery summary in chat. https://paceandstaystrong.com/pacepal-agent.txt

**Already installed the face?** On your phone, open Connect IQ Store → your device → My Watch Faces → PacePal → Settings. Copy step **1. Start message for your AI assistant**. The phone uses the following wording. If you started on the website, continue in the same chat.

> Connect my Garmin for my first recovery summary and send daily advice to my PacePal watch face. https://github.com/atomchung/pacepal-recovery

Paste it into your own Grok Bot or your OpenAI Dot in ChatGPT. Include your choices in the same message. For example, “One summary today” or “Morning recovery on my watch at 7 am Taipei time, morning questions in chat.” You can also ask for bedtime cards, workout recaps or a draft plan. To resume, return to the same assistant and ask it to reuse your pairing and choices.

Use a private workspace with Python 3.9+, HTTPS and secure secret storage. From the website, follow its assistant guide to download and verify the kit, then open the bundled SKILL.md. An authorized Git installation can also open [SKILL.md](https://github.com/atomchung/pacepal-recovery/blob/main/SKILL.md) and update in place with `git pull --ff-only origin main`. Reuse the existing pairing, credentials and schedules.

Legacy `fallback` calls accept `--lang` and skip delivery without reading or changing any card. Exit 11 means nothing to send. The independent `morning --post` flow needs an agent to finish an `awaiting_agent` result per the guide and stop on `published`. A Git update alone cannot turn a shell-only schedule into an agent.

1. **Connect Garmin and pair your watch without detour.** Verify your Garmin key first. For a chat-only reading, you immediately get your full baseline-backed recovery summary and can stop there. For watch cards, your assistant continues straight into pairing (enable **2. Enable Agent Mode**, save, reopen, paste the 8-character code from step 3, and send the test card) before delivering your full summary—hold the center of the watch face to trigger a sync within 5 minutes and confirm **SETUP OK**.
2. **Start light with daily questions.** Ongoing chat starts with just two default questions (symptoms and how you feel today)—no upfront 5-question interview required; add habit questions anytime later.
3. **Get a baseline schedule.** For ongoing use your assistant asks only when you usually wake up (07:30 if unanswered), then creates the jobs: on the watch, a morning card update and a 20:00 workout recap and bedtime card update; in chat, one recovery summary each morning. It reports each next run and how to change or pause it. Ask in chat at any time, for example “How is my recovery today?” or “Review today's workout.” Say so if you want one summary or no schedule. Existing accepted plans stay active, and new plans are drafted only on request.

Ask “Which services are on, where will I receive them, and when is the next one?” Your assistant checks Grok Routines or Dot’s Scheduled list and reports active, paused and missing jobs. Timed jobs have a local next run. Event-driven jobs have a trigger condition. If the job list is unavailable, the status is unknown.

The 20:00 run picks up workouts synced by then. To wake Grok Bot from a watch event, pair the face and set up the [Grok Routine trigger](#workout-recap).

## What happens between bedtime and the next day?

At the agreed time the bedtime card appears. After the target time, the received goal stays visible. Hold to read its date and full details until a later morning card arrives. A workout can temporarily take priority. Withdrawn cards are removed.

The assistant can work with complete, partial or missing overnight measurements and explains the evidence available. Routine syncs and rereads keep the same recommendation. If you usually record sleep (at least 4 of the previous 7 nights), the morning card waits until last night's sleep is in Garmin. Before that upload, Body Battery still shows the pre-sleep low and resting heart rate comes from partial data, so both read worse than reality and the card does not rely on them. While it waits, the watch shows its normal face. Long-press shows the usual pages (the card, or today's body stats from the watch when there is no card) plus one last page, "Sync sleep in the Garmin Connect app", and asks the assistant to check again. The card appears soon after sleep reaches Garmin, at any time before 18:00 local time, so it still helps an afternoon or evening workout. If sleep has not arrived by 18:00, there is no morning card that day and the watch shows no notice. If you rarely wear the watch to bed, nothing changes: the card arrives right away without sleep.

On the watch, the morning card relies on the [workout webhook](#workout-recap) to wake the assistant: your first wrist raise of the morning, later looks at the watch, a long-press refresh and the assistant's planned recheck times all wake it. At least one scheduled morning check stays as well, in case a wake is lost. An assistant that cannot receive the webhook needs, with your agreement at setup, a morning check every hour from 06:00 to 18:00 local time, 18:00 included. Without either, a late-sleep or late-sync day may get no morning card. Bedtime cards do not wait: once the morning card is out, or sleep is still missing at 18:00, the assistant also publishes a bedtime card that has not gone out yet. When today's sleep is still missing at 18:00, or you rarely record sleep, the assistant sizes tonight from your usual sleep need and wake time.

You can give the assistant new information and ask it to revise or withdraw advice. The watch applies that change on its next successful sync. Updates are silent, with no vibration, phone follow-up or morning replay. You can ask the assistant to list, correct or remove its saved context. Recovery keeps its own private context and plan, separate from Long Run Hybrid Coach.

## What will I see with a plan?

The morning recommendation brings today's session together with last night's recovery and yesterday's activity. For example, “You slept an hour less after yesterday's long run, so keep today's planned jog easy.” Your assistant uses the measurements Garmin actually recorded.

After exercise, your assistant checks what you did, any feedback you shared, the morning's recovery context and what else you have planned. It uses those facts to write one useful sentence. If you lifted this morning and want to run tonight, it can suggest when to reassess how your legs feel. It gives a rest range only when the evidence supports one. When there is no new action, the assistant can keep just the activity record.

A plan can include two different sports on the same day. After exercise the agent confirms any remaining session against the morning assessment and actuals. Cancelled or uncertain arrangements are omitted. The same night's unexpired sleep target carries across midnight. Use local `start_time` (such as `19:00`) for a known start, or leave the sessions simply listed for today. A session whose start time has passed no longer appears as next. Workout feedback is triggered by a completed Garmin record. A planned start time is for display. Each saved workout has its own receipt. When two recaps arrive before one watch sync, the single day slot shows the latest useful workout by its actual completion time.

## Which assistant should I open?

- **Grok Bot.** Open a private chat with your own Bot. Pairing with live Garmin data and morning and bedtime cards on a Forerunner 570 have been confirmed. On 1.1.5 the wearer opened a manually resent workout recap and its synced version matched the Bridge receipt. For an event-driven workout recap, set up a [Grok Routine](#workout-recap). Check the event receipt, Routine run, Bridge card version and recap on your watch in order. This workout-to-wrist path still awaits a live test.
- **OpenAI Dot.** Open your own Dot in ChatGPT and give it access to the authorized kit. Try “Run a workout recap with the sample activity.” A manual chat request delivered a card to an isolated Bridge and a simulated watch read it back. Before using live data, verify that the runner can store secrets privately and retrieve them in a later task. A direct external webhook for a personal Dot is unverified. For scheduled checks, inspect the job under Scheduled and a completed run in Activity. A one-time scheduled test ran without another chat message. Dot reported separate cards for two late-arriving sample workouts and simulated watch readbacks of v2 and v3. Reusing live credentials across tasks, recurring delivery and physical watch display still await verification.

## Connect Garmin and read the first summary

1. Sign in to Garmin Connect in your browser. From Profile & Account → Settings, open Personal API Key and select Create Key, read and accept the terms, choose an expiry and copy the key when it appears. [Garmin key settings](https://connect.garmin.com/app/settings/personalApiToken) · [Garmin support](https://support.garmin.com/en-US/?faq=HfTwLfw1Gn2A7WS1GdAMH8)
2. Save the key as `GARMIN_PERSONAL_API_KEY` in the private secret store of the environment that runs the kit. Set `GARMIN_BRIEF_TZ` to your timezone, for example `America/New_York`. If the kit runs on your own computer, you can enter the key directly into `~/.config/garmin/connect-personal-api-key` with owner-only permissions (600). Keep keys and long-lived tokens out of chat, public issues and watch settings.
3. From the directory containing `SKILL.md`, your assistant runs `python3 scripts/brief.py check`. With a real key, `status: ok` and `key_verified: true` confirm Garmin accepted it. For an expired key, create a replacement in Garmin and update Secrets.
4. Your assistant runs `python3 scripts/brief.py morning --preview` and explains today's available measurements. Missing measurements are labelled individually. If you wore the device and know its upload is pending, sync to Garmin Connect and try again. This leaves today's scheduled brief available and sends no card.

## Install and pair a watch face

**Already paired?** To keep your existing pairing, leave Agent Mode on. Your assistant runs `python3 scripts/brief.py watch-status` to check the pairing and last reported version and sync time. A missing or old version may need another sync. Switching Agent Mode off unpairs the face.

1. Open the listing on your phone, check compatible devices and install or update PacePal in Connect IQ Store. Sync with Garmin Connect and select PacePal on your watch. You'll see the walking creature. [PacePal on Connect IQ](https://apps.garmin.com/apps/096df627-5c78-428b-8eda-e6dec8f78f5b)
2. Open the installed PacePal face in Connect IQ Store → Settings. The public PacePal 1.1.6 listing includes Agent Mode. To pair a new watch, enable **Agent Mode** and save. Keep an existing pairing enabled and check its status. If the option is missing, check device compatibility, update PacePal and sync Garmin Connect. You can use chat while waiting.
3. For a new pairing, keep the phone and watch connected. Reopen the settings for the **AI assistant pairing code**, or read it on the watch if your version only shows the switch. The eight-character code is single-use and expires in 15 minutes. In private chat, give the code to your assistant. It runs `python3 scripts/brief.py pair --code <CODE>` and saves the long-lived credential privately. If the host only stores secrets as environment variables, enter the code on the pairing page yourself and save its `WRIST_BRIDGE_TOKEN` and `WRIST_BRIDGE_URL` in Secrets. Use one pairing method. [Wrist Bridge pairing](https://wrist-bridge-production.up.railway.app/p?lang=en)

Wrist Bridge receives the text sent to the watch, which can include recovery measurements. The Garmin key stays with your assistant. [Bridge privacy](https://wrist-bridge-production.up.railway.app/privacy?lang=en)

## Confirm the first card

Pairing writes the first-card test itself; to resend it later, your assistant runs `python3 scripts/brief.py check --bridge`. Either way this writes a setup card to the day slot sized to cover the expected sync window. A positive `test_card_ver` confirms Bridge acceptance. Keep the phone connected until **SETUP OK** appears on the watch (or hold the center of the watch face to trigger a sync within 5 minutes), then long-press the center to read it. Tell the assistant you saw it. If the face still shows the pairing code or no card, the watch did not receive its credential: turn Agent Mode off and on in PacePal Settings and pair the new code. Scheduled services are a separate choice in step 3 above.

If it doesn't appear, check that the paired face is selected, open Garmin Connect and sync. Ask the assistant for `last_sync_at` and `expected_watch_sync_within_min` from the test. If a new code expires, wait for the next code on the watch and reopen its phone settings. Follow the watch's retry instruction if it explicitly shows **Pair paused**. For support, share the model, version and redacted error, keeping codes, keys and health data private. [Report a problem](https://github.com/atomchung/pacepal-recovery/issues)

<a id="workout-recap"></a>

## How do I get a recap after exercise?

**Choose what starts the assistant.** Ask it to check today's workouts for an on-demand recap. For a regular check, agree on a local time and verify the enabled job in your assistant's scheduler. To wake Grok Bot after exercise, first pair a PacePal face that supports Agent Mode, then follow the steps below. A webhook lets Wrist Bridge notify a Routine in your own Bot.

Already using a Grok Routine? Ask your assistant to inspect the existing registration with `watch-status` and check its purpose and enabled state in Grok Routines. Keep the existing webhook. Point workout jobs that still call `activity --post` directly, including scheduled checks and catch-up jobs, to the entry point in step 1. Update an older ZIP to a release that includes the workflow first, then verify at step 3. A bare post returns `awaiting_agent` when an activity is available and leaves it pending.

1. **Create the Routine in your Grok Bot.** Ask, “Create a webhook Routine for PacePal's completed workout event. In a Git installation, run `git pull --ff-only origin main` in the existing release checkout, verify the tracked files are clean and HEAD matches the fetched FETCH_HEAD, then read and follow [`workflows/post-workout.md`](workflows/post-workout.md). If a check or update fails, stop and report it. For an installed ZIP, read the workflow from the installed files.” Open the Routine's Webhook section. Its address is labelled **POST to** on desktop and **URL** on the phone. Each pairing registers one URL, so this Routine also receives `morning_awaiting_sleep` while today has no morning card: on your first wrist raise of the morning, on a long-press refresh, or at a recheck time the assistant planned. The workflow hands that event to [`workflows/morning-sleep.md`](workflows/morning-sleep.md). If you add a filter, allow `reason = activity_completed` and `morning_awaiting_sleep`. With a filter on `activity_completed` alone, the morning card depends on hourly morning runs. The JSON body contains only `reason` and a Unix timestamp `at`. Your assistant reads workout data privately after it wakes. [Grok's trigger guide](https://docs.grok.com/grok-bot/routine-triggers)
2. **Register the Routine with your paired Bridge.** Enter the Routine URL in your assistant's private secret store as `PACEPAL_WAKE_URL` and its full copied Authorization header or its value starting with `Bearer ` as `PACEPAL_WAKE_AUTHORIZATION`. Have the assistant run `python3 scripts/brief.py wake register` and confirm `webhook_configured` is true with `python3 scripts/brief.py watch-status`. Keep both values out of chat, screenshots and issues.
3. **Check what happened after a workout.** Once the face syncs an activity-completed event to Bridge, read `webhook_delivery` in `watch-status` for the latest time, result and any available HTTP status. Morning wakes have their own receipt in `morning_wake_delivery`. HTTP 200 means Grok accepted the request. A filter can still skip the event. Open the Bot's chat to confirm a matching Routine ran and see its result. For a Git installation, ask which commit ran. When the result is `set_card`, verify the Bridge card version. The returned card version confirms Bridge acceptance. Seeing that workout on your watch after sync confirms wrist delivery. If `webhook_delivery_supported` is false or absent, delivery is unknown. On a Bridge with receipt support, a null `webhook_delivery` means there is no recorded result to inspect.
4. **If Grok wakes before the workout reaches Garmin**, sync the watch to Garmin Connect. A pairing also has a 30-minute cooldown for workout events. A `cooldown` result means the event is held: `watch-status` shows it as `webhook_deferred_at`, and the first watch sync after the cooldown sends one request for all held events. Ask for another check in the same chat, or use an already authorized internal silent catch-up. This does not send a proactive notification. Keep at most one pending follow-up per user and end it after that check. An already-enabled workout check later that day can also catch up. Deduplicate by the Garmin activity ID once a record appears. The webhook timestamp cannot identify which activity triggered it. If the host cannot check again on its own, use the manual check. Verify the scheduled follow-up's next run before relying on it.

To stop event-driven recaps, have your assistant run `python3 scripts/brief.py wake remove`, verify with `watch-status`, then pause the Grok Routine and its follow-up checks. You can manage the morning brief, bedtime cards and watch pairing separately.

Weekly reviews and habit statistics are deferred; journal questions continue only in relevant conversations.
