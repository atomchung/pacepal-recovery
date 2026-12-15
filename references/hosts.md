# Host differences

PacePal's first hosts are Grok Bot, OpenAI Dot and Meta Muse. They differ in where credentials live,
how jobs start and what the user has to approve. Give the user only their own host's steps, and
pass its kind to `pair --host KIND` and `setup`.

| | Grok Bot (`grok`) | OpenAI Dot (`dot`) | Meta Muse (`muse`) |
| --- | --- | --- | --- |
| Garmin key | Secrets: `GARMIN_PERSONAL_API_KEY` | Secrets: `GARMIN_PERSONAL_API_KEY` | A custom connector; `brief.py` gets a token instead (below) |
| Bridge token | Secrets: `WRIST_BRIDGE_TOKEN` | Secrets: `WRIST_BRIDGE_TOKEN` | The file `pair --wait` writes |
| Jobs | Routines | Scheduled tasks | Scheduled tasks and one hook |
| Workout recap | A Routine started by the workout webhook | The next scheduled check; Dot has no webhook | The hook's wake (below) |
| User approval | None beyond Secrets | None beyond Secrets | Each of three sites, once, in chat |
| Daily questions | One question card holding every question | The options listed; a reply of numbers or words | One question per message with tappable options (below) |

On Grok and Dot each run can start on a fresh machine, so issue the code with
`pair --host KIND --print-token` and store its token in Secrets in that turn.

## Grok webhook

Register the Routine yourself, in one command (Grok Bot's account, 2026-12-15):

```sh
PACEPAL_WAKE_URL='URL' PACEPAL_WAKE_AUTHORIZATION="Bearer $ROUTINE_WEBHOOK_SECRET_ID" python3 scripts/brief.py wake register
```

`URL` is what Grok returned; `ID` the first 12 characters of the Routine's ID, in capitals. The
shell fills the key in: don't print it. Editing a Routine keeps its URL and key.

## Meta Muse

These facts come from observing Muse, as of 2026-12-11; Meta's documentation does not describe
them. When Muse's own card says otherwise, follow the card.

**Tappable replies.** When a result carries `reply_options`, call the `muse.create_options` tool
with their translated labels and put the embed token it returns in the reply. Make that request the
only one in the reply, and wait for the answer before you go on: a tap arrives as the user's next
message with the label's text, and a typed answer counts the same. The buttons allow one choice, so
each set answers one request.

**Daily questions.** Send the first open question with its options as `muse.create_options`. When the
answer arrives, record it with `--question ID` as [journal.md](journal.md) describes, then send the next open
question from `journal today --date FOR_DATE`, until none is left or the user moves on.

**Garmin key.** Muse keeps keys in connectors instead of Secrets. Create a custom connector for
`personal.connectapi.garmin.com` with placement `custom_header:Authorization`. Muse sends the stored
value as the whole header and adds no prefix, so ask the user to type `ApiKey`, one space, then the
key into Muse's secure card, for example `ApiKey 7f3a…`, and never into the chat. Garmin answers
HTTP 400 `Authentication missing` when the prefix is missing and HTTP 401 when the key is wrong. A
placement cannot be changed after it is created: fixing it means reconnecting, and the user types
the key again.

Name the connector's provider `garmin-personal`, not `garmin`. Muse does not test the key when the
user submits the card. When the card says it cannot connect and asks to check the API key (Chinese
interface: 「無法連結。請檢查 API 金鑰並再試一次。」) whatever the user types, the key is not the
cause, so do not ask for a new key; a new provider name has worked. Call `request_api_access` again
with a new provider name, such as `garmin-personal-2`, and the same settings. If that name also
fails, stop and tell the user the card is failing on Muse's side. Record the provider that
connected in the setup note, and rewrite the token exchange in every existing Muse job and the hook's
prompt to name it.

**Token for `brief.py`.** `brief.py` sends its own requests, which do not pass through the
connector, so the key never reaches Garmin from it. At the start of every run, in chat and in each
scheduled job, exchange the key for a token with the connector's helper: an empty `POST` to
`/personalapitoken-service/personal-api/personal-api-key/token` returns `access_token`. Write that
token to `~/.config/garmin/connect-access-token` with mode 600 before calling `brief.py`, and keep it
out of command lines, environment files and logs. A token lasts about 24 hours. `check` then
returns `key_source: host_token`. A token that expired or that Garmin refused stops the run with
exit `config` or `auth`; exchange a new one and run again. A scheduled run does not read this file:
when you create a Muse job, write the exchange, naming the connector, and the token file into the
job's own instructions, before its `job_text`. To stop PacePal on Muse, also delete the hook, every
Garmin connector PacePal created and that file.

**Bridge token.** Muse has no Secrets that reach a job as an environment variable. Keep the Bridge
token in `~/.config/garmin/wrist-bridge-token`, where `pair --wait` saves it; chat and scheduled
jobs share the home directory. Do not use `--print-token` on Muse. If a later run finds no token file,
for example because Muse replaced the machine, pair again.

**Approvals.** Muse holds a request to a site it has not been allowed to reach on a review card,
which appears in the side panel's shield tab or above the message box as a task that needs review.
Three sites need it: GitHub (cloning and `update`), Garmin (the card names `garmin.com`, which
covers `personal.connectapi.garmin.com`) and `wrist-bridge-production.up.railway.app`. On each card the user picks the option that always allows
the site (Chinese interface: 「這個網站一律允許」). That covers the chat and scheduled jobs: verified
for Garmin and Wrist Bridge, including a job that has read health data, and expected for GitHub. The option that allows only one scheduled task has to be
picked again for each job and each site, and a card left unanswered times out and skips that run,
so do not suggest it. Ask for the three approvals during setup in chat, before any job is created.
A request still held for approval makes `brief.py` stop with exit `transient` after its timeout:
tell the user where the card is, then run again.

**Wake hook.** Muse has no address Wrist Bridge can call, so use the `hook` tier: a Muse hook runs
`scripts/muse_hook.sh` every `interval_seconds` (5 minutes). It asks Wrist Bridge for a new wake and
wakes you only when there is one. The hook contract (`$HATCH_HOOK_RUNTIME`, its `silent` and `wake`
helpers, `hooks.add`, `hooks.dry_run`) comes from third-party descriptions
([muse-poller-sdk](https://github.com/jvall0228/muse-poller-sdk)), not from Meta's documentation, so
test each step before the next:

1. `hooks.dry_run` the script from the checkout. It has to end exactly `silent no_new_wake`. The
   script turns every failure into a `silent` code instead of an error: `no_token` (the hook cannot
   read the Bridge token file), `token_refused` (pair again), `bridge_unreachable` (it cannot reach
   Wrist Bridge, for example a site approval is missing), `poll_failed` (it cannot run the
   checkout). Fix the cause and run it again.
2. Run the hook entry's `register_command`, then `hooks.dry_run` again: Bridge's test wake has to
   come back as a `wake` whose payload has `"reason":"ping"`. Each wake is handed over once, so to
   try this step again, run `register_command` again first.
3. `hooks.dry_run` once more: it has to end `silent no_new_wake`, which shows the hook keeps its
   state between runs.
4. Only then `hooks.add` the script with `interval_seconds` and a prompt that exchanges the Garmin
   token as above, then runs the entry's `command` in the checkout with the hook's payload on stdin.

If a step fails, delete the hook, run `wake remove` and `setup` again with `--trigger cron`, and tell
the user the workout recap waits for a scheduled check.
