# OpenAI Dot

Pass `--host dot` to `onboarding`, `pair` and `setup`.

- **Garmin key.** Secrets, as `GARMIN_PERSONAL_API_KEY`.
- **Bridge token.** Secrets, as `WRIST_BRIDGE_TOKEN`. Each Dot run can start on a fresh machine, so
  issue the code with `pair --host dot --print-token` and store its token in Secrets in that turn.
- **Jobs.** Scheduled tasks; list them from Scheduled and Activity.
- **Workout recap.** The next scheduled check; Dot has no webhook.
- **User approval.** None beyond Secrets.
- **Daily questions.** The options listed; a reply of numbers or words.
