# Setup, services and status

## What the host needs

PacePal needs a personal assistant with Python 3.9+, Git, outbound HTTPS and private credential
storage; [hosts.md](hosts.md) covers how each host differs. If one is missing, say which before you
ask for any key.

Clone https://github.com/atomchung/pacepal-recovery into the user's private workspace, or run
`python3 scripts/brief.py update` in an existing checkout.

## Progress

Run `onboarding --channel watch|chat` before your first setup reply and after each step:

- Add `--once` when the user wants a single reading.
- Add `--jobs FILE` when you can list the host's jobs.

Show the user where they are and what happens next, in their own words and language:

- `next_by: assistant`: do that step in the same turn, then run `onboarding` again.
- `next_by: user`: end the reply with that one request.
- `next_by: watch`: say when to look, from `wait_min`. Meanwhile, do the steps in `while_waiting`.

Mark a stage done only when `onboarding` says `done`. Neither your memory nor the user's word counts
as proof. When the user says the face is installed, run `onboarding --user-reports face_installed`.

After each step, update a private setup note in the workspace with the next unfinished step and the
host job IDs. Keep credentials, codes and health readings out of it.

## Connect Garmin

1. Set the user's IANA timezone as `GARMIN_BRIEF_TZ`.
2. Send the user to the [Garmin Connect key settings](https://connect.garmin.com/app/settings/personalApiToken).
   They put the key in the host's Secrets as `GARMIN_PERSONAL_API_KEY` (Muse: a connector), for
   example: "把金鑰存進 Secrets 的 GARMIN_PERSONAL_API_KEY，存好告訴我。" A key pasted in chat must be replaced.
3. Run `check`. The key works when it returns `key_verified: true`.

Then give the first reading in chat from `morning --preview`. On the watch path, do it while the
watch is pairing. A user who wanted one reading is done here.

## Pair the watch

The watch path needs the PacePal face with Agent Mode. Without Agent Mode, offer the chat path.

1. **Get a code.** Run `pair --host KIND`. KIND names this assistant: `dot`, `grok`, `claude`,
   `muse`, `codex`, `chatgpt`, `gemini`, `openclaw`, `hermes` or `other`. Add `--source site` if the start
   message's link has `from=site`, `--source watch` for PacePal's settings message (it links to this
   repo). `next.say` says where to type it.
2. **Follow the pairing.** Run `pair --wait`. It waits up to 90 seconds, so allow the tool call two
   minutes. Each result's `next` gives what to tell the user and the command to run next, either now
   or after the user confirms. Repeat until `stage` is `test_card_seen`. Say pairing is done only
   then. When the user lost the code, or it expired, run `pair --new`.
3. **Publish the first cards.** At `test_card_seen` the result carries `first_cards`. Handle its
   tasks as in SKILL.md. Write no onboarding text on cards.

**Keep the token.** At `watch_claimed`, `brief.py` saves the Bridge token in
`~/.config/garmin/wrist-bridge-token`, which a host that starts each run on a fresh machine loses.
[hosts.md](hosts.md) says which hosts do. There, store the `token` from `pair --print-token` in
Secrets as `WRIST_BRIDGE_TOKEN` in the same turn. Later runs read it from there.

The service counts as working only after the first scheduled run reaches Wrist Bridge:
`watch-status --receipts` shows that day's card. If that run exits with `auth` or `config` about the
token, the storage did not survive, and the watch has to be paired again.

## Daily service

For ongoing use, create the jobs as part of setup, without asking whether the user wants a
schedule and without waiting for their wake time: when they have not given one, `setup` uses the
median wake time from Garmin.
A single reading creates no jobs.
PacePal never asks questions or sends reminders on its own, so create no journal or question jobs.

1. **Pick the trigger tier this host supports.** Choose the highest one:
   - `webhook`: an HTTPS request starts a job, such as a Grok Routine with a webhook. Watch path
     only.
   - `timer`: a run can schedule one more run of itself.
   - `cron`: jobs run only at fixed daily times.
   - `none`: the host cannot run jobs on its own.
2. **Save the setup.** Run
   `setup --channel watch|chat --trigger TIER --tz TZ --host KIND`, adding `--wake HH:MM` when
   the user gave a time. It prints `required_triggers`.
3. **Create one host job per entry, with its `command` exactly as printed.**
   - A `schedule` entry runs daily at `time_local`.
   - The `webhook` entry needs the user to put the job's URL in Secrets as `PACEPAL_WAKE_URL` and
     its Authorization header as `PACEPAL_WAKE_AUTHORIZATION`. They type both themselves, never in
     chat. Then run its `register_command`. The job pipes the request body to `command` on stdin.
4. **Check the jobs.** Run `services status --jobs FILE` with the host's job rows (see Status
   below). Setup is complete when `gaps` is empty.

Tell the user:

- what you created and each next run in their local time;
- the wake time used;
- how to change or stop it;
- that they can ask any time, for example "how is my recovery today".

If the host cannot create jobs, say that nothing arrives on its own, and give them a sentence to
send each morning.

## Change or stop

- **Change services or the wake time:** run `setup` again with the full `--services` list. Then
  make the host jobs match the new `required_triggers`.
- **Stop one service:** run `teardown --service NAME`.
  1. Delete the host jobs for each slot in `host_slots_to_remove`.
  2. Give the remaining jobs the commands from the returned `required_triggers`.
- **Switch to chat only but keep the watch paired:** run `teardown --all --keep-pairing`.
- **Stop PacePal:** run `teardown --all`, then delete every PacePal host job and any token in
  Secrets.

## Set up again after an update

A `setup_outdated` task comes from a job an older PacePal made. If the conversation already shows
today's message about it, submit `delivered` without repeating it. Otherwise tell the user, in their
language, that PacePal was updated and its scheduled jobs have to be set up again, that until then
no card reaches their watch (on the chat path: no scheduled message), and ask whether to do it now.
When they agree:

1. Run `setup` with the choices from the task's `job_choices` and the setup note; ask only for the
   rest.
2. Pair each PacePal job (its command runs `scripts/brief.py`) with the printed entry of the same
   `id`, else the same slot after `run`. Edit a paired job in place to the entry's `command` and
   time, so a webhook job keeps its URL. Create each unpaired entry; delete each unpaired job.
3. A job the host cannot edit is deleted and created anew; a new webhook job needs the `webhook`
   steps of Daily service.
4. Check the jobs with `services status --jobs FILE`.

## Status

For "what is enabled", read the host's PacePal jobs (Grok: Routines; Dot: Scheduled and Activity).
Pass them to `services status --jobs FILE` as a JSON array. Each row carries the job's real values:

```json
[{"id": "pacepal-morning", "service": "morning", "channel": "watch", "trigger": "schedule",
  "enabled": true, "next_run": "2030-01-02T07:15:00+08:00"}]
```

- The evening job gives one row for each enabled service among `bedtime` and `activity`.
- The webhook job gives one row for each enabled service among `morning` and `activity`, with
  `trigger: "webhook"` and no `next_run`.
- When the host cannot list its jobs, omit `--jobs`; the result then reports them as unknown.

`expected_jobs` lists the jobs the saved setup calls for, each with its `purpose`, and `job_check`
names the ones missing, disabled or unexpected. Report the enabled services, the next deliveries in
local time, every entry in `gaps` and `job_check`, and offer to fix those. For the watch,
`watch-status --receipts` adds card versions, views and the last sync.
