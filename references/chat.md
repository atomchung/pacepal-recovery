# Chat replies

Guide for `morning_chat`, `activity_chat` and `bedtime_chat` tasks. Write the message from the
task's `evidence`, send it, then submit `{"decision": "delivered"}` with the task's
`submit.command`; submit `{"decision": "skip"}` when nothing was sent. Either way the item is not
offered again today.

The writing rules are in [SKILL.md](../SKILL.md).
