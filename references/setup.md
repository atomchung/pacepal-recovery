# Setup, services and status

## What the host needs

PacePal needs a personal assistant with Python 3.9+, Git, outbound HTTPS and private credential
storage. If one is missing, say which before you ask for any key.

Clone https://github.com/atomchung/pacepal-recovery into the user's private workspace, or run
`python3 scripts/brief.py update` in an existing checkout; it follows the newest release.

## Progress

Run `onboarding` before your first setup reply and after each step, with the flags from the user's
answers, `--source` as for `pair` below, and `--jobs FILE` when you can list the host's jobs.

Tell the user where they are and what comes next, in their language: the current stage's steps as a
numbered list, each other stage in one line. Name stages as PacePal's, such as "PacePal × Garmin
API", not as Garmin features.

- `next_by: assistant`: do that step in the same turn, then run `onboarding` again.
- `next_by: user`: end the reply with that one request and its `reply_options`.
- `next_by: watch`: say when to look, from `wait_min`; meanwhile do the steps in `while_waiting`.

**Reply options.** Offer them as the host's tappable choices ([hosts.md](hosts.md)), else as short
replies, each label in the user's language. Match the answer to an option: run its `command`, or
`onboarding` with its `flags` from then on; with neither, help with that step and ask again. A tap
only answers: `check` and `pair --wait` still decide whether a step worked. Skip what the user's
messages already answered.

Mark a stage done only when `onboarding` says `done`, not on memory or the user's word.

After each step, keep a private setup note in the workspace: the next unfinished step, the flags from
the user's answers and the host job IDs, never credentials, codes or health readings.

## Connect PacePal to the Garmin API

1. Set the user's IANA timezone as `GARMIN_BRIEF_TZ`.
2. The user creates a key and saves it as the `onboarding` steps say. Muse: [hosts.md](hosts.md).
3. Run `check` (Muse: after the token exchange). The key works when it returns `key_verified: true`.

Then give the first reading in chat from `morning --preview` in SKILL.md's reply shape (watch
path: while the watch pairs). A user who wanted one reading is done.

## Pair the watch

The watch path needs the PacePal face with AI Assistant Mode. Without it, offer the chat path.

1. **Get a code.** Run `pair --host KIND` (KIND from its help) with `--source`:
   `site` if the start message's link has `from=site`, `watch` for PacePal's settings message (it
   links to this repo). `next.say` says where to type it.
2. **Follow the pairing.** Run `pair --wait`. It waits up to 90 seconds, so allow it two
   minutes. Each result's `next` gives what to tell the user and the command to run next: now, or
   after the user answers its `reply_options`. Repeat until `stage` is `test_card_seen`. Say pairing
   is done only then. When the user lost the code, or it expired, run `pair --new`.
3. **Publish the first cards.** `first_cards` comes with the code, `test_card_seen` or `setup`. Handle its
   tasks as in SKILL.md. Write no onboarding text on cards.

**Keep the token.** `brief.py` keeps the Bridge token in `~/.config/garmin/`. Where runs can start
on a fresh machine, store it in Secrets when you issue the code ([hosts.md](hosts.md)); the first
scheduled run shows whether a later run finds it.

## Daily service

For ongoing use, create the jobs as part of setup without asking whether the user wants a schedule
or waiting for their wake time (`setup` then uses Garmin's median). A single reading creates no jobs.
The morning job brings the daily questions: create no journal, question or reminder jobs.

1. **Pick the highest trigger tier this host supports:**
   - `webhook` (watch path): an HTTPS request starts a job (a Grok Routine with a webhook).
   - `hook` (watch path): a host hook polls Wrist Bridge and starts a job on a wake (Muse).
   - `timer`: a run can schedule one more run of itself.
   - `cron`: jobs run only at fixed daily times.
   - `none`: the host cannot run jobs on its own.
2. **Save the setup.** Run
   `setup --channel watch|chat --trigger TIER --tz TZ --host KIND`, adding `--wake HH:MM` when
   the user gave a time. It prints `required_triggers`.
3. **Create one host job per entry that runs its `command`, exactly as printed, in the PacePal
   checkout.** Muse jobs: [hosts.md](hosts.md).
   - A `schedule` entry runs daily at `time_local`.
   - The `webhook` entry needs the user to put the job's URL in Secrets as `PACEPAL_WAKE_URL` and
     its Authorization header as `PACEPAL_WAKE_AUTHORIZATION`. They type both themselves, never in
     chat. Then run its `register_command`; it works when `webhook_working` is true.
   - The `hook` entry: [hosts.md](hosts.md).
4. **Check the jobs.** Run `services status --jobs FILE` with the host's job rows (Status below).
   The jobs are in place when `gaps` is empty.

End setup with a reply that tells the user what you created and each first run in their local
time, the wake time used, how to change or stop it, and that they can ask about recovery any time.
On the watch path, add that you will tell them how the first run went.
Ask only what a result's `next` asks: it says in which reply to ask about a wake time taken from
Garmin.

If the host cannot create jobs, say nothing arrives on its own; give them a sentence to send each
morning.

## Change or stop

- **Change services, wake time, card language (`--lang`) or chat copies (`--no-mirror-chat`):**
  run `setup` again with the full `--services` list, then make the host jobs match the new
  `required_triggers`.
- **Stop one service:** run `teardown --service NAME`.
  1. Delete the host jobs for each slot in `host_slots_to_remove`.
  2. Give the remaining jobs the commands from the returned `required_triggers`.
- **Switch to chat only but keep the watch paired:** run `teardown --all --keep-pairing`.
- **Stop PacePal:** run `teardown --all`, then delete every PacePal host job and any token in
  Secrets.

## Set up again after an update

A `setup_outdated` task comes with a run of a job an older setup made. If the chat shows
this notice, submit `delivered` without repeating it. Otherwise tell the user, in their language,
that PacePal was updated and cards keep coming: what each of the evidence's `changes` does, how
to turn it off. Offer to set the jobs up again. When they agree:

1. Run `setup` with the choices from the task's `job_choices` and the setup note; ask only for the
   rest.
2. Pair each PacePal job (its command runs `scripts/brief.py`) with the printed entry of the same
   `id`, else the same slot after `run`. Edit a paired job in place to the entry's `command` and
   time, so a webhook job keeps its URL. Create each unpaired entry; delete each unpaired job.
3. A job the host cannot edit is deleted and created anew; a new webhook job or hook needs its
   steps in Daily service.
4. Check the jobs with `services status --jobs FILE`.

## Status

For "what is enabled", read the host's PacePal jobs (Grok: Routines; Dot: Scheduled and Activity).
Pass them to `services status --jobs FILE` as a JSON array. Each row has the job's real values:

```json
[{"id": "pacepal-morning", "service": "morning", "channel": "watch", "trigger": "schedule",
  "enabled": true, "next_run": "2030-01-02T07:15:00+08:00"}]
```

- The evening job gives one row for each enabled service among `bedtime` and `activity`.
- The webhook job or hook gives one row for each enabled service among `morning` and `activity`,
  with its `trigger` (`webhook` or `hook`) and no `next_run`.
- `jobs_version`: the number after `--jobs-version` in its command, else 0.
- A host that cannot list its jobs: omit `--jobs`; they are reported as unknown.

Report the enabled services, the next deliveries in local time and every entry in `gaps` and
`job_check`; offer to fix them. For the watch, `watch-status --receipts` adds card versions,
views and the last sync.
