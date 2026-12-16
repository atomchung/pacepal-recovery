---
name: test_data_cleanup
description: Removes what a PacePal test left on a Muse test account. Use only when the user names test_data_cleanup.
---
# Test data cleanup

Removes what PacePal left on this Muse test account, so the next test starts like a new user. It keeps
the Garmin connector and its key, so the tester does not type the key every time. It removes nothing
else. Never use Reset Muse.

The user asks for one of two modes:

- **check**: do step 1, report, and change nothing.
- **clean**: do every step. Asking for `clean` is the user's approval to delete the PacePal items
  found in step 1. Do not ask again.

When the user also asks to remove the connector, treat it as one more item to remove.

This account is used only for PacePal tests, so an item belongs to PacePal when its name, command, prompt or content mentions PacePal, Garmin, Wrist
Bridge, `brief.py`, `muse_hook.sh` or paceandstaystrong.com. When you cannot tell, keep it and report
it. Keep this skill, Agentic Feature Tour, and Muse's own scheduled jobs. Do not write about this run
in memory. Never print a token, key or pairing code.

Below, `SCAN` is `python3 ~/workspace/custom-skills/test_data_cleanup/scripts/leftovers.py`. Every time,
add `--ignore ~/side-chats/CHAT_ID` with the ID of the chat you are in, and add `--keep-connector` unless
the user asked to remove the connector.

## 1. List

Run `SCAN list`, `cron.list` (with disabled jobs), `hooks.list`, `tracking.list`, `chat.list` (with
archived chats), `permissions.list_active` and `muse.connector_search` for Garmin. Write down the
PacePal items.

`SCAN list` prints `delete` for files this skill deletes itself and `mentions` for files that mention
PacePal, and `unread` for files it could not check. It exits 0 only when it printed none of these.
`kept` lines are the Garmin connector and do not count as left.

Done when every tool above has answered. Report a tool that failed as `NOT CHECKED`, never as clean.

## 2. Stop the jobs

Remove each PacePal job with `cron.remove` and each PacePal hook with `hooks.remove`.

Done when `cron.list` and `hooks.list` show none.

## 3. Unpair the test watch

In a checkout that `SCAN list` printed, run `python3 scripts/brief.py teardown --all` and read `pairing`:

- `removed` or `already_removed`: the pairing is `CLEAN`.
- `no_token`, or no checkout to run it from: go on, but report the pairing as `NOT CHECKED`. A watch
  can still be paired when its token is gone, so the tester checks it from the watch.
- `remove_failed`: stop here and report it. Deleting the files would leave the pairing active with no
  token to remove it.

When there is no checkout but `~/.config/garmin/wrist-bridge-token` or `wrist-bridge-token.pending`
exists, stop here too. When the result has `secret_to_remove`, report that name under "Remove by hand".

## 4. Delete the files

Run `SCAN delete`. It deletes the PacePal checkouts, `~/.config/garmin` and the PacePal state
directory, and without `--keep-connector` also the Garmin connector files. This cannot be undone. Exit 2 means the watch is still paired: go back to
step 3.

Done when `SCAN list` prints no `delete` line.

## 5. Clear the memory

Go through each file in `mentions`. When the file is only about PacePal, such as a setup note, use
`trash.put`. Otherwise remove only the PacePal lines and keep the rest of the file as it is.

Do not run `forget.plan` or `forget.confirm`: they also reset what the Feed learned, which is not part
of the test.

Done when every `mentions` file left is one you decided to keep. Report each of those, and each `unread`
file, by path.

## 6. Delete the goals and side chats

Delete each PacePal goal that `tracking.list` shows with `tracking.delete`. Goals are records, not
files, so `SCAN list` does not find them.

Delete each PacePal side chat with `chat.delete`, except the chat you are in.

## 7. Check again and report

Repeat step 1 and run `muse.memory_search` for PacePal and for Garmin. The search index can return a
deleted line for a few minutes: when the file no longer holds that line, count memory as `CLEAN` and
say the index is behind.

Then reply with one line per item: schedules, hooks, pairing, files, memory, goals, side chats, connector,
site approvals. Give each one of these results:

- `CLEAN`: you listed it again and found nothing. For files and memory, `SCAN list` exited 0.
- `KEPT`: the Garmin connector, when the user did not ask to remove it.
- `LEFT`: what remains, and why.
- `NOT CHECKED`: what you could not check, and why.

End with what you cannot delete, under "Remove by hand":

- The site approvals for PacePal that `permissions.list_active` shows: github.com, garmin.com,
  wrist-bridge-production.up.railway.app and paceandstaystrong.com. Leave out a site it does not show.
  In Settings, setting a site to "Ask" (Chinese interface: 「詢問」) removes it.
- The Garmin connector and its key, only when the user asked to remove them. You cannot list keys, so
  ask the user to look in Settings. Report the connector as `LEFT` when `muse.connector_search` or
  `SCAN list` still shows it, else as `NOT CHECKED`.
- The chat you are in, by name, and any messages in the main chat that mention PacePal.
