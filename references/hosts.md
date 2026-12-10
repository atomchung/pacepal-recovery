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
| User approval | None beyond Secrets | None beyond Secrets | Each new site a job reaches, once |

On Grok and Dot each run can start on a fresh machine, so store the Bridge token in Secrets with
`pair --host KIND --print-token`. On Dot, confirm that a later task can read the Secrets before you
rely on them.

## Meta Muse

These facts were observed on Muse on 2026-12-10. Meta's documentation does not describe them. When
Muse's own card says otherwise, follow the card.

**Garmin key.** Muse keeps keys in connectors instead of Secrets. Create a custom connector for
`personal.connectapi.garmin.com` with placement `custom_header:Authorization`. Muse sends the stored
value as the whole header and adds no prefix, so ask the user to type `ApiKey`, one space, then the
key into Muse's secure card, for example `ApiKey 7f3a…`, and never into the chat. Garmin answers
HTTP 400 `Authentication missing` when the prefix is missing and HTTP 401 when the key is wrong. A
placement cannot be changed after it is created: fixing it means reconnecting, and the user types
the key again.

**Token for `brief.py`.** `brief.py` sends its own requests, which do not pass through the
connector, so the key never reaches Garmin from it. At the start of every run, in chat and in each
scheduled job, exchange the key for a token with the connector's helper: an empty `POST` to
`/personalapitoken-service/personal-api/personal-api-key/token` returns `access_token`. Write that
token to `~/.config/garmin/connect-access-token` with mode 600 before calling `brief.py`, and keep it
out of command lines, environment files and logs. A token lasts about 24 hours. `check` then
returns `key_source: host_token`. A token that expired or that Garmin refused stops the run with
exit `config` or `auth`; exchange a new one and run again.

**Bridge token.** Muse has no Secrets that reach a job as an environment variable. Keep the Bridge
token in `~/.config/garmin/wrist-bridge-token`, where `pair --wait` saves it; chat and scheduled
jobs share the home directory. Do not use `--print-token` on Muse.

**Approvals.** The first time a scheduled job reaches a site, Muse holds the run on a review card
until someone approves it: GitHub for `update`, Wrist Bridge, and possibly Garmin. Before the first
scheduled run, tell the user to choose "Always allow this scheduled task" on each of these cards.
Only the user can grant it, and nothing reaches the watch until they do. After the first scheduled
time, check the run in Muse and say which card, if any, is still waiting.

**Not yet verified on Muse.** Whether a scheduled job can use the connector's helper, since its
sandbox may withhold the credential, and whether a job can still post a card after it has read
health data. Until both are confirmed, tell the user that Muse's daily watch cards are in testing.
