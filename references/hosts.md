# Host-specific steps

## Meta Muse (in testing)

Muse keeps the Garmin key in a custom connector instead of Secrets.

1. Create the connector for `personal.connectapi.garmin.com` with placement
   `custom_header:Authorization`.
2. Tell the user to type `ApiKey`, one space, then the key into Muse's secure card. As of
   2026-12-10 Muse sends the stored value as the whole header, with no prefix of its own. Without
   the prefix Garmin answers HTTP 400 `Authentication missing`; a wrong key gets HTTP 401.
3. `brief.py` cannot attach a connector credential, so `check` returns HTTP 400 on Muse even with
   a correct key. Exchange the token with Muse's connector helper, write it to `brief.py`'s token
   cache, then run `morning --preview`.

Scheduled watch delivery on Muse is unverified.
