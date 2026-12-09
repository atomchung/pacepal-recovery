# Chat replies

Read this for a `morning_chat`, `activity_chat` or `bedtime_chat` task, and for any recovery
reading or workout review you write in a conversation.

**Submitting a chat task.** Write the message from the task's `evidence` and send it in the user's
private chat. Then submit:

- `{"decision": "delivered"}` once the host confirms the message was sent;
- `{"decision": "skip"}` when nothing was sent.

Either way the item is not offered again today. In a conversation where the user asked, the message
is your reply: submit `delivered`, then give the whole message as your final reply.

## A reading or a review

Write in the user's language:

1. **Line 1:** the status and today's advice. In a review, line 1 says what was recorded.
2. **Line 2:** the date of the data, and the numbers against the user's ranges.
3. **At most two more short lines:** the reason, or a labelled estimate.

After these lines, add pending journal questions or more detail only when they help. A reported
symptom replaces this layout with the one in SKILL.md's Safety section.

## Bedtime

Give tonight's in-bed time and when the reminder appears. The bedtime card leaves the watch face at the recommended in-bed time. If the user's sleep need or wake time
changed, say why the time moved.

## Journal answers

When the user's message is journal answers, confirm what was recorded and what is still unknown.
Add a reading only if they ask. The journal itself is in [journal.md](journal.md).
