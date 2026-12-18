# Setup, services and status

## What the host needs

Check for Python 3.9+, Git, outbound HTTPS and private credential storage before asking for a key. Report any gaps.

Clone https://github.com/atomchung/pacepal-recovery into the user's private workspace, or run
`python3 scripts/brief.py update` in an existing checkout.

## Progress

Run `onboarding --host KIND` before your first setup reply and after each step, with the flags from the
user's answers, `--source` as for `pair` below, and `--jobs FILE` when you can list the host's jobs.

Read the one file `host_guide` names: your host's keys, jobs, approvals and tappable replies. Null
means this guide is enough. KIND is `other` when `--help` does not list your assistant.

Tell the user where they are and what comes next, in their language: the current stage's steps as a
numbered list, each other stage in one line. Name stages as PacePal's, such as "PacePal × Garmin
API", not as Garmin features.

- `next_by: assistant`: do that step in the same turn, then run `onboarding` again.
- `next_by: user`: end the reply with that one request and its `reply_options`.
- `next_by: watch`: say when to look, from `wait_min`; meanwhile do the steps in `while_waiting`.

**Reply options.** Offer them as the host's tappable choices, else as short
replies, each label in the user's language. Match the answer to an option: run its `command`, or
`onboarding` with its `flags` from then on; with neither, help with that step and ask again. A tap
only answers: `check` and `pair --wait` still decide whether a step worked. Skip what the user's
messages already answered.

Mark a stage done only when `onboarding` says `done`.

After each step, update the private setup note with the next step, the user's flags and verified
host job IDs. Keep credentials, codes and health readings out.

## Connect PacePal to the Garmin API

1. Set the user's IANA timezone as `GARMIN_BRIEF_TZ`.
2. The user creates a key and saves it as the `onboarding` steps say.
3. Run `check`. Tell the user the key works on `key_verified: true`.

Give the first reading in chat in SKILL.md's reply shape: on the watch path from `pair`'s
`first_reading`, else from `morning --preview`. Compare sleep, HRV and resting heart rate with
the user's ranges and suggest one activity. A user who wanted one reading is done.

## Pair the watch

The watch path needs the PacePal face with AI Assistant Mode. Without it, offer the chat path.

1. **Get a code.** Run `pair --host KIND` (KIND from its help) with `--source`:
   `site` if the link has `from=site`; `watch` for PacePal's settings message; else none.
   Retry truncated `pair` output for the same code and open tasks. Publish `first_cards` and set
   up daily service now. Give the reading, schedule and any storage issues first. Finish with
   `next.say`'s steps, the code and a request to confirm Save.
2. **Follow the pairing.** Run `pair --wait` (allow two minutes). Follow each `next` message and
   command now or after the user's `reply_options` answer. Repeat, describing the pending step
   (「等手錶收卡」). Confirm pairing only at `stage: test_card_seen`. For lost or expired codes
   run `pair --new`.
3. **The first cards.** Handle `first_cards` tasks as in SKILL.md. No onboarding text on cards.

**Keep the token.** If jobs run on fresh machines, save the Bridge token in Secrets when issuing
the code. The first scheduled run checks access.

## Daily service

For ongoing use, create the jobs in setup without asking whether the user wants a schedule or for
their wake time (`setup` uses Garmin's median). A single reading creates no jobs.
The morning job brings the daily questions: create no journal, question or reminder jobs.

1. **Pick the highest trigger tier this host supports:**
   - `webhook` (watch path): an HTTPS request starts a job (a Grok Routine with a webhook).
   - `hook` (watch path): a host hook polls Wrist Bridge and starts a job on a wake (Muse).
   - `timer`: a run can schedule one more run of itself.
   - `cron`: jobs run only at fixed daily times.
   - `none`: the host cannot run jobs on its own.
2. Run `setup --channel watch|chat --trigger TIER --tz TZ --host KIND --note FILE` with the
   private `setup-note.md` outside version control. Add `--wake HH:MM` when the user gave a time. If
   `setup_note_saved` is false, verify the private path before retrying.
3. Pass only `required_triggers` to job creation. Keep setup output in memory.
   Create one job per entry; copy its `job_text` as the whole text. Muse adds to it.
   - A `schedule` entry runs daily at `time_local`.
   - The `webhook` entry: create the job, then run its `register_command` yourself as
     `host-grok.md` says. It works when `webhook_working` is true; until then
     follow the result's `next` or error message.
   - The `hook` entry: as `host-muse.md` says.
4. Pipe the host job rows to `services status --jobs -`. Jobs are in place once `gaps` and each
   `job_check` list are empty.

Say in a line which daily updates you created, the wake time used and how to change or stop them,
without every job's time. Tell the user they can ask about recovery any time. On the watch path, say
you'll report the first run. Ask only what the result's `next` asks.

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

1. Run `setup` with the task's `job_choices` and the setup note; ask only for the rest.
2. Pair each PacePal job (its command runs `scripts/brief.py`) with the entry of the same `id`, else
   the same slot after `run`. Edit a paired job in place: set the entry's time and `job_text`; of the
   old text keep only Muse's token exchange. A webhook job keeps its URL; register it only if it
   never worked. Create unpaired entries, delete unpaired jobs.
3. A job the host cannot edit is deleted and created anew; a new webhook job or hook needs its
   steps in Daily service.
4. Check the jobs with `services status --jobs FILE`.

## Status

Read the host's PacePal jobs. Pass their real values to `services status --jobs -` as a JSON array.

```json
[{"id": "pacepal-morning", "service": "morning", "channel": "watch", "trigger": "schedule",
  "enabled": true, "next_run": "2030-01-02T07:15:00+08:00"}]
```

- The evening job gives one row for each enabled service among `bedtime` and `activity`.
- The webhook job or hook gives one row for each enabled service among `morning` and `activity`,
  with its `trigger` (`webhook` or `hook`) and no `next_run`.
- `jobs_version`: the number after `--jobs-version` in its command, else 0.
- A host that cannot list its jobs: omit `--jobs`; they are reported as unknown.

For each active service, name the earliest upcoming enabled `next_run` in local time when known.
Name and offer to fix each `gaps` and `job_check` entry. `watch-status --receipts` adds card
versions and views. Say the watch is connected only when its `connection.state` is `recent`; follow its `note`.
