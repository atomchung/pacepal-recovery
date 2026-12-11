# Host differences

PacePal's first hosts are Grok Bot, OpenAI Dot and Meta Muse. They differ in where credentials live,
how jobs start and what the user has to approve. Give the user only their own host's steps, and
pass its kind to `pair --host KIND` and `setup`.

| | Grok Bot (`grok`) | OpenAI Dot (`dot`) | Meta Muse (`muse`) |
| --- | --- | --- | --- |
| Garmin key | Secrets: `GARMIN_PERSONAL_API_KEY` | Secrets: `GARMIN_PERSONAL_API_KEY` | A custom connector; `brief.py` gets a token instead (below) |
| Bridge token | Secrets: `WRIST_BRIDGE_TOKEN` | Secrets: `WRIST_BRIDGE_TOKEN` | The file `pair --wait` writes |
| Jobs | Routines | Scheduled tasks | Scheduled tasks |
| Workout recap | A Routine started by the workout webhook | The next scheduled check; Dot has no webhook | The next scheduled check |
| User approval | None beyond Secrets | None beyond Secrets | Each of three sites, once, in chat |

On Grok and Dot each run can start on a fresh machine, so store the Bridge token in Secrets with
`pair --host KIND --print-token`. On Dot, confirm that a later task can read the Secrets before you
rely on them.

## Meta Muse

These facts were observed on Muse on 2026-12-10 and 2026-12-11. Meta's documentation does not
describe them. When Muse's own card says otherwise, follow the card.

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
connected in the setup note, and rewrite the token exchange in every existing Muse job to name it.

**Token for `brief.py`.** `brief.py` sends its own requests, which do not pass through the
connector, so the key never reaches Garmin from it. At the start of every run, in chat and in each
scheduled job, exchange the key for a token with the connector's helper: an empty `POST` to
`/personalapitoken-service/personal-api/personal-api-key/token` returns `access_token`. Write that
token to `~/.config/garmin/connect-access-token` with mode 600 before calling `brief.py`, and keep it
out of command lines, environment files and logs. A token lasts about 24 hours. `check` then
returns `key_source: host_token`. A token that expired or that Garmin refused stops the run with
exit `config` or `auth`; exchange a new one and run again. A scheduled run does not read this file:
when you create a Muse job, write the exchange, naming the connector, and the token file into the
job's own instructions, before its `command`. To stop PacePal on Muse, also delete every Garmin
connector PacePal created and that file.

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

**Verified on Muse.** A scheduled job exchanged the key with the connector's helper, ran `check`
and `morning --preview`, and posted to Wrist Bridge after reading health data, with no approval
waiting. **Not yet verified:** pairing a watch, a real card reaching the watch, and the daily jobs
that `setup` creates. Until those are confirmed, tell the user that Muse's daily watch cards are in
testing.
