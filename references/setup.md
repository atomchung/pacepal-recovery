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

Keep stages private. Explain the next step in the user's language.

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

Give one practical suggestion from `pair`'s `first_reading` or, without pairing, from
`morning --preview`. Explain what matters in plain language. A single reading ends here.

## Pair the watch

If installation fails, pause watch setup. With Garmin data, give today's advice in chat
from `morning --preview` first. Then help with the reported issue or ask where they got stuck.
Keep the watch preference. A preview needs no code, schedule or channel switch.

1. **Get a code.** Run `pair --host KIND`. Add `--beta` only if they say 1.2.2 Beta.
   Skip version questions. Use `--source`:
   `site` if the link has `from=site`; `watch` for PacePal's settings message; else none.
   Retry truncated output with the same flags. Publish `first_cards` and set
   up daily service now. Give the reading, schedule and any storage issues first. Finish with
   `next.say`'s steps, the code and a request to confirm Save.
2. **Follow pairing.** Run `pair --wait` (allow two minutes). Follow `next` and its `reply_options`.
   When still waiting after a recheck, send the entire `reply` verbatim, with no commentary.
   Confirm only at `test_card_seen`. On expiry repeat the request. For a lost code repeat with `--new`.
3. **The first cards.** Handle `first_cards` tasks as in SKILL.md. No onboarding text on cards.

**Keep the token.** A private file shared with future jobs suffices. Only fresh machines need
Secrets at code issue. Pending means awaiting the watch. The first job checks access.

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

Distinguish `morning_timing.wake_reference` from `first_planned_check`. When confirming
the wake time, call it the wake time. Report checks only from verified jobs.
Close with any remaining action and what the user will see next. A check time cannot
guarantee delivery. Keep the closing reply to the services requested. Save planning
invitations for the first-week prompts. Ask only what `next` asks.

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

For `setup_outdated`, submit `delivered` if the chat already shows the notice. Otherwise
explain why the update matters, that cards continue, and any change to user controls.
Offer to update the jobs. If they agree, follow these steps.

1. Run `setup` with the task's `job_choices` and the setup note; ask only for the rest.
2. Pair each PacePal job (its command runs `scripts/brief.py`) with the entry of the same `id`, else
   the same slot after `run`. Edit a paired job in place: set the entry's time and `job_text`; of the
   old text keep only Muse's token exchange. A webhook job keeps its URL; register it only if it
   never worked. Create unpaired entries, delete unpaired jobs.
3. A job the host cannot edit is deleted and created anew; a new webhook job or hook needs its
   steps in Daily service.
4. Verify with `services status --jobs FILE`. Confirm only observed job changes. A scheduled
   time proves neither delivery nor which card first used an update.

## Status

Pass actual host job rows to `services status --jobs -` as JSON.

```json
[{"id": "pacepal-morning", "service": "morning", "channel": "watch", "trigger": "schedule",
  "enabled": true, "next_run": "2030-01-02T07:15:00+08:00"}]
```

- Split evening by enabled service (`bedtime`, `activity`).
- Split `webhook` or `hook` by enabled service (`morning`, `activity`), without `next_run`.
- `jobs_version` is the command's `--jobs-version` or 0.
- No listing available? Omit `--jobs`. Status is unknown.

Use saved settings and host jobs to answer what is running and what needs attention. Give
the next check from `next_run_local` when relevant. When `journal_with_morning` is true, explain
that questions come in chat with morning checks and have no separate job.
A paused evening job skips that update. Morning checks can still produce the bedtime card and catch up on workouts.
Explain `gaps` and `job_check`. Offer fixes only for broken jobs. Keep working checks. For watches use
`watch-status --receipts` for versions and views. Call it connected only for
`connection.state` of `recent` and follow its `note`.
