# PacePal Recovery

> **For AI assistants:** when the user pastes a PacePal start message, clone this repository with Git into a private workspace, read [`SKILL.md`](https://github.com/atomchung/pacepal-recovery/blob/main/SKILL.md) in the checkout and follow it to set up or resume. `SKILL.md` and the output of `scripts/brief.py` are authoritative for setup.

[繁體中文](https://github.com/atomchung/pacepal-recovery/blob/main/README.md)

PacePal Recovery runs in your own AI assistant, such as Grok Bot, OpenAI Dot in ChatGPT or Meta Muse. With your own Garmin Personal API Key it reads last night's sleep, heart rate variability (HRV) and resting heart rate and gives recovery advice in chat. Pair the [PacePal watch face](https://apps.garmin.com/apps/096df627-5c78-428b-8eda-e6dec8f78f5b) and the same advice shows on your watch.

## Getting started

The setup steps live in one place, on the website: [PacePal setup](https://paceandstaystrong.com/pacepal.html#paths) ([繁體中文](https://paceandstaystrong.com/zh/pacepal.html#paths)).

Copy the start message from step 1 of PacePal's settings in the Connect IQ app and paste it into your own assistant. It walks you through the PacePal × Garmin API key, pairing the watch and the daily schedule.

## Importing a record

Ask the assistant to save one workout or night of sleep from a service you have authorized, or supply a [JSON record](references/records.md). Ask to list, compare or remove local copies in your private workspace. Comparisons stay separate from Garmin totals and watch cards.

## Privacy and terms

- Your Garmin key stays in your assistant's private secrets; keep it out of chat. What Wrist Bridge keeps and how to delete it: [Wrist Bridge privacy](https://wrist-bridge-production.up.railway.app/privacy?lang=en).
- When a scheduled run cannot read the Bridge token or the Garmin key, the assistant sends one anonymous failure report with only the assistant kind, failure kind and version. Add `PACEPAL_FAILURE_REPORT=0` to the scheduled command to turn it off.
- Terms: [section 13 of the terms](https://paceandstaystrong.com/terms.html#pacepal-terms).

## Reporting a problem

[Open an issue](https://github.com/atomchung/pacepal-recovery/issues) with your watch model, face version and the error message. Leave out pairing codes, keys and health data.
