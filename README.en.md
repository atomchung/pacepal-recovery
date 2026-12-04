# PacePal Recovery

[繁體中文指南](https://github.com/atomchung/pacepal-recovery/blob/main/README.md)

Ask your own AI assistant how you slept and which recovery signals your Garmin recorded. You can read your first summary in chat with any device that syncs the relevant measurements to Garmin Connect. To see a short card or today's workout on your wrist, add a compatible PacePal watch face with Agent Mode. Journal answers stay in your private assistant workspace.

## Start or resume setup

Choose one message and paste it into your private assistant. Use the same message in the same workspace to continue later.

**Start in chat** (no PacePal installation needed)

> Use the SKILL.md at https://github.com/atomchung/pacepal-recovery to help me see my first Garmin recovery summary in chat.

**Start with the watch face**

> Set up recovery tips and workouts on my PacePal watch face.
>
> https://github.com/atomchung/pacepal-recovery

Your assistant needs a private workspace that runs Python 3.9 or later, can reach Garmin over HTTPS and can store secrets. Watch delivery also needs access to Wrist Bridge. For a daily message while you're away, your assistant needs a scheduler and access to your delivery channel. Grok Bot has paired with a Forerunner 570 and delivered a recovery card. Check other hosts by following the steps below.

Your assistant opens [SKILL.md](https://github.com/atomchung/pacepal-recovery/blob/main/SKILL.md) and runs the included scripts. During the private trial it needs authorized repo access or the trial package. Extract the entire package into its private workspace before setting up keys. [Download ZIP](https://github.com/atomchung/pacepal-recovery/archive/refs/heads/main.zip)

1. **Connect my assistant.** In chat, verify your Garmin key and read the first available measurements. For watch delivery, check the installed face and pairing first, then verify Garmin and confirm the test card on your wrist. You can stop after a one-time summary.
2. **Choose my daily questions.** To keep a journal, agree on questions, options and usual answers with your assistant. The default set includes five questions, including symptoms. Answer in chat. Your assistant saves replies by date and can compare them with Garmin measurements once enough records accumulate.
3. **Confirm my plan and service.** Choose recovery only, bring your existing plan, or ask for a draft based on your recent training, goals and available time. Review it before activation. For automatic delivery, your assistant checks the actual jobs, timezone and next run, and explains what to expect and how to change or pause it. On-demand use is available independently.

For an automatic workout recap, pair the watch first, then set up the [Grok Routine trigger](#workout-recap).

## What will I see with a plan?

The morning recommendation brings today's session together with last night's recovery and yesterday's activity. For example, “You slept an hour less after yesterday's long run, so keep today's planned jog easy.” Your assistant uses the measurements Garmin actually recorded.

After exercise, your assistant checks what you did, any feedback you shared, the morning's recovery context and what else you have planned. It uses those facts to write one useful sentence. If you lifted this morning and want to run tonight, it can suggest when to reassess how your legs feel. It gives a rest range only when the evidence supports one. Without a coach's message the card shows the workout record.

A plan can include two different sports on the same day. Use local `start_time` (such as `19:00`) for a known start, or leave the sessions simply listed for today. A session whose start time has passed no longer appears as next. Workout feedback is triggered by a completed Garmin record. A planned start time is for display. A Bridge with per-activity support can accept separate cards for multiple workouts, but the watch has one daytime slot and may only display the last one. Your assistant checks the connected service's capability.

## Connect Garmin and read the first summary

1. Sign in to Garmin Connect in your browser. Open Personal API Key, select Create Key, read and accept the terms, choose an expiry and copy the key when it appears. [Garmin key settings](https://connect.garmin.com/app/settings/personalApiToken) · [Garmin support](https://support.garmin.com/en-US/?faq=HfTwLfw1Gn2A7WS1GdAMH8)
2. Save the key as `GARMIN_PERSONAL_API_KEY` in the assistant's Secrets settings. Set `GARMIN_BRIEF_TZ` to your timezone, for example `America/New_York`. Keep keys and long-lived tokens out of chat, public issues and watch settings.
3. From the directory containing `SKILL.md`, your assistant runs `python3 scripts/brief.py check`. With a real key, `status: ok` and `key_verified: true` confirm Garmin accepted it. For an expired key, create a replacement in Garmin and update Secrets.
4. Your assistant runs `python3 scripts/brief.py morning --preview` and explains today's available measurements. Missing measurements are labelled individually. If you wore the device and know its upload is pending, sync to Garmin Connect and try again. This leaves today's scheduled brief available and sends no card.

## Install and pair a watch face

1. Open the listing on your phone, check compatible devices and install or update PacePal in Connect IQ Store. Sync with Garmin Connect and select PacePal on your watch. You'll see the walking creature. [PacePal on Connect IQ](https://apps.garmin.com/apps/096df627-5c78-428b-8eda-e6dec8f78f5b)
2. In Connect IQ Store, open the installed PacePal face's settings. Trial users with a separate build open **PacePal Beta**. To connect a new watch, enable **Agent Mode** and save. If your installed version only shows the walking face (such as 1.0.0), check for an update or use chat until a compatible version is available.
3. Keep the phone and watch connected. Reopen the settings for the **AI assistant pairing code**, or read it on the watch if your version only shows the switch. The eight-character code is single-use and expires in 15 minutes. In private chat, give the code to your assistant. It runs `python3 scripts/brief.py pair --code <CODE>` and saves the long-lived credential privately. If the host only stores secrets as environment variables, enter the code on the pairing page yourself and save its `WRIST_BRIDGE_TOKEN` and `WRIST_BRIDGE_URL` in Secrets. Use one pairing method. [Wrist Bridge pairing](https://wrist-bridge-production.up.railway.app/p?lang=en)
4. For an existing pairing, leave Agent Mode on. Your assistant runs `python3 scripts/brief.py watch-status` to check the pairing and last reported version and sync time. A missing or old version may need another sync. Switching Agent Mode off unpairs the face.

Wrist Bridge receives the text sent to the watch, which can include recovery measurements. The Garmin key stays with your assistant. [Bridge privacy](https://wrist-bridge-production.up.railway.app/privacy?lang=en)

## Confirm the first card

Once Garmin and pairing are verified, ask for a first-card test. Your assistant runs `python3 scripts/brief.py check --bridge`. This writes a 40-minute setup card to the day slot. A positive `test_card_ver` confirms Bridge acceptance. Keep the phone connected until **SETUP OK** appears on the watch, then long-press the center to read it. Tell the assistant you saw it. Scheduled services are a separate choice in step 3 above.

If it doesn't appear, check that the paired face is selected, open Garmin Connect and sync. Ask the assistant for `last_sync_at` and `expected_watch_sync_within_min` from the test. If a new code expires, wait for the next code on the watch and reopen its phone settings. Follow the watch's retry instruction if it explicitly shows **Pair paused**. For support, share the model, version and redacted error, keeping codes, keys and health data private. [Report a problem](https://github.com/atomchung/pacepal-recovery/issues)

<a id="workout-recap"></a>

## How do I get a recap after exercise?

**Choose what starts the assistant.** Ask it to check today's workouts for an on-demand recap. For a regular check, agree on a local time and verify the enabled job in your assistant's scheduler. To wake Grok Bot after exercise, first pair a PacePal face that supports Agent Mode, then follow the steps below. A webhook lets Wrist Bridge notify a Routine in your own Bot.

1. **Create the Routine in your Grok Bot.** Ask, “Create a webhook Routine that follows this kit's SKILL.md to check my Garmin activity and prepare a recap whenever PacePal reports a completed workout.” Open the Routine's Webhook section. Its address is labelled **POST to** on desktop and **URL** on the phone. If you add a filter, match `reason = activity_completed`. The JSON body contains only `reason` and a Unix timestamp `at`. Your assistant reads workout data privately after it wakes. [Grok's trigger guide](https://docs.grok.com/grok-bot/routine-triggers)
2. **Register the Routine with your paired Bridge.** Enter the Routine URL in your assistant's private secret store as `PACEPAL_WAKE_URL` and its full copied Authorization header or its value starting with `Bearer ` as `PACEPAL_WAKE_AUTHORIZATION`. Have the assistant run `python3 scripts/brief.py wake register` and confirm `webhook_configured` is true with `python3 scripts/brief.py watch-status`. Keep both values out of chat, screenshots and issues.
3. **Check what happened after a workout.** Once the face syncs an activity-completed event to Bridge, read `webhook_delivery` in `watch-status` for the latest time, result and any available HTTP status. HTTP 200 means Grok accepted the request. A filter can still skip the event. Open the Bot's chat to confirm a matching Routine ran and see its result. With a compatible kit, the assistant reads the synced activity, previews it and publishes the card for that activity. The returned card version confirms Bridge acceptance. Seeing that workout on your watch after sync confirms wrist delivery. If `webhook_delivery_supported` is false or absent, delivery is unknown. On a Bridge with receipt support, a null `webhook_delivery` means there is no recorded result to inspect.
4. **If Grok wakes before the workout reaches Garmin**, sync the watch to Garmin Connect. A pairing also has a 30-minute webhook cooldown. A `cooldown` result means this event did not send another request. Ask for another check in the same chat or agree on one follow-up about 10 minutes later on the same local day. Keep at most one pending follow-up per user and end it after that check. An already-enabled workout check later that day can also catch up. Deduplicate by the Garmin activity ID once a record appears. The webhook timestamp cannot identify which activity triggered it. If the host cannot check again on its own, use the manual check. Verify the scheduled follow-up's next run before relying on it.

To stop event-driven recaps, have your assistant run `python3 scripts/brief.py wake remove`, verify with `watch-status`, then pause the Grok Routine and its follow-up checks. You can manage the morning brief, bedtime reminders and watch pairing separately.
