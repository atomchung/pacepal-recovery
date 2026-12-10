# Chat replies

Read this for a `morning_chat`, `activity_chat`, `bedtime_chat` or `pairing_replaced` task, a
bedtime question, or journal answers. Write chat messages in the shape from SKILL.md's "Replying in
chat". A `morning_chat` task that carries `journal_ask` also asks those questions after the
reading, as [journal.md](journal.md) describes.

**Submitting a chat task.** Write the message from the task's `evidence` and send it in the user's
private chat. Then submit:

- `{"decision": "delivered"}` once the host confirms the message was sent;
- `{"decision": "skip"}` when nothing was sent.

Either way the item is not offered again today. In a conversation where the user asked, the message
is your reply: submit `delivered`, then give the whole message as your final reply.

## Another assistant took over the watch

A `pairing_replaced` task comes from a scheduled run: since `evidence.replaced_on` the watch is
paired with `evidence.assistant`, so no card reaches it from here. Tell the user once, in their
language, and offer two choices: stop PacePal here (`teardown --all`, then delete its host jobs), or
pair this assistant again (`pair`), which takes the watch back. When the new pairing is with this
same assistant, its jobs still hold the old Bridge token: store the new one instead. Change nothing
until the user chooses, then submit `delivered`.

## Bedtime

Give tonight's in-bed time and when the reminder appears. The bedtime card leaves the watch face at
the recommended in-bed time. If the user's sleep need or wake time changed, say why the time moved.

## Journal answers

When the user's message is journal answers, confirm what was recorded and what is still unknown.
Add a reading only if they ask. The journal itself is in [journal.md](journal.md).
