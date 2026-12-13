# Chat replies

Read this for a `morning_chat`, `activity_chat`, `bedtime_chat` or `pairing_replaced` task, a
bedtime question, or journal answers. Write chat messages in the shape from SKILL.md's "Replying in
chat". A `morning_chat` task that carries `journal_ask` also asks those questions after the
reading, as [journal.md](journal.md) describes.

**Submitting a chat task.** Write the message from the task's `evidence`. Submit `delivered` as the
task's `input` describes: in a job run once the host confirms it sent the message; in a
conversation, where your final reply is the only way to the user, with the message itself. Submit
`skip` when nothing goes to the user. Either way the item is not offered again today.

**A fact to check.** A fact in `private_context` marked `review: true` has had no end date for a
week. End the message with one short question whether the facts so marked still hold, quoting the
user's words, and say each stops counting from its `expires_on` without a reply. Submitting
`delivered` records the question (a `--preview` records it when it hands the fact over), so it is
never asked again; with no answer a fact simply expires.

## Another assistant took over the watch

A `pairing_replaced` task comes from a scheduled run: since `evidence.replaced_on` the watch is
paired with `evidence.assistant`, so no card reaches it from here. Tell the user once, in their
language and plain words, and let them choose: stop PacePal here, or pair this assistant again,
which takes the watch back. Change nothing until they answer; submit `delivered` once the message
is sent. If they stop, run `teardown --all` and delete its host jobs; if they pair again, `pair`.

## A morning without last night's data

With `no_overnight_data` in a `morning_chat` task, the user did not wear the watch to bed. Say so
first, then give today's advice from training load, yesterday's workouts and the plan.

## Bedtime

Give tonight's in-bed time and when the reminder appears. The bedtime card leaves the watch face at
the recommended in-bed time. If the user's sleep need or wake time changed, say why the time moved.

## Journal answers

When the user's message is journal answers, confirm what was recorded and what is still unknown.
Add a reading only if they ask. The journal itself is in [journal.md](journal.md).
