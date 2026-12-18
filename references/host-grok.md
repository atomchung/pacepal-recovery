# Grok Bot

Pass `--host grok` to `onboarding`, `pair` and `setup`.

- **Garmin key.** Secrets, as `GARMIN_PERSONAL_API_KEY`.
- **Bridge token.** Secrets, as `WRIST_BRIDGE_TOKEN`. Each Grok run can start on a fresh machine, so
  issue the code with `pair --host grok --print-token` and store its token in Secrets in that turn.
- **Jobs.** Routines.
- **Workout recap.** A Routine started by the workout webhook (below).
- **User approval.** None beyond Secrets.
- **Daily questions.** One question card holding every question.

## Workout webhook

Register the Routine yourself (Grok Bot's account, 2026-12-15):

```sh
PACEPAL_WAKE_URL='URL' PACEPAL_WAKE_AUTHORIZATION="Bearer $ROUTINE_WEBHOOK_SECRET_AB12CD34EF56" python3 scripts/brief.py wake register
```

`AB12CD34EF56` stands for the first 12 characters of the Routine's ID, in capitals. Never print
the key. Editing a Routine keeps its URL and key.
