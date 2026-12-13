# Optional Apple Health enrichment

Garmin stays the primary source for HRV, Body Battery, stress, training load and overnight
recovery. When the host assistant has Apple Health access (for example Meta Muse), it can pass
supplemental readings that Garmin does not carry—non-Garmin workouts, body composition and gait
asymmetry—without changing Wrist Bridge or blocking morning cards.

## Passing readings to `brief.py`

Before `morning --preview`, `morning --channel watch|chat` or `run morning`:

- **Apple Health is already connected:** read the last 7 days of workouts, body composition
  (`body_mass_kg`, `body_fat_pct`, `lean_body_mass_kg`, `bmi`) and gait
  (`walking_asymmetry_pct`, `walking_steadiness_pct`, `double_support_pct`), write them to a
  temporary JSON file, and pass `--apple-health FILE`. Delete the file once the run returns: it
  holds raw health data. `brief.py` deduplicates workouts against Garmin by timestamp (+/-15
  minutes or >50% overlap) and marks Apple Health as connected.
- **Host supports Apple Health, not yet connected:** do not interrupt a normal morning run. Pass
  `--apple-health-status available` so `brief.py` knows the host can connect later.
- **Host has no Apple Health tool:** omit both flags.

Expected JSON shape (fields missing from Apple Health are omitted):

```json
{
  "workouts": [
    {
      "workout_type": "traditionalStrengthTraining",
      "start_datetime": "2026-12-10 12:05:05",
      "end_datetime": "2026-12-10 13:04:50",
      "timezone": "Asia/Taipei",
      "active_duration_sec": 3585.5,
      "distance_meters": 0.0,
      "energy_burned_kcal": 134,
      "hr_average_bpm": 87.5,
      "hr_max_bpm": 113
    }
  ],
  "body_composition": [
    {"date": "2026-12-10", "body_mass_kg": 84.57, "body_fat_pct": 22.7}
  ],
  "gait": [
    {"date": "2026-12-12", "walking_asymmetry_pct": 4.2, "walking_steadiness_pct": 92.0}
  ]
}
```

Missing, stale or unreadable Apple Health files never hold up or change the Garmin card; the
evidence then carries `apple_health_note` instead of `apple_health`.

## Using `evidence.apple_health`

- **Garmin stays primary:** Apple Health readings do not change `overnight_deviation` or Garmin's
  `recovery_score`, and do not override a Garmin rest or easy-day call.
- **Chat only:** Apple Health values (weight, body fat, gait, heart rate, details of non-Garmin
  workouts) and the health reasons drawn from them stay in chat. No card field states them, because
  card text passes through Wrist Bridge to the watch.
- **Morning cards:** use only fresh items (`external_activities` within 48 hours; `gait` with
  `fresh_for_card: true`). A non-Garmin strength session or an elevated walking asymmetry can make
  the card more conservative without the card saying why; explain it in chat.
- **Workouts:** `external_workouts_7d` lists only workouts compared with Garmin and not found
  there; `workouts_not_compared` counts those Garmin could not be checked against, which may be
  Garmin copies: do not count them as extra training.
- **Chat and weekly reviews:** use `body_composition` trends (`trend_7d`, `trend_28d`) and
  `external_workouts_7d` alongside Garmin load and HRV. Check `stale_days` before citing a weight
  reading as current.

## Progressive onboarding

Do not mention Apple Health during initial setup.

- **First weekly review:** when a scheduled Monday run carries `--apple-health-status available` and
  the user has not connected or declined, `weekly_review.apple_health_prompt` holds the invitation
  text; append it once at the end of the review (`submit` records it on delivery). Outside a
  scheduled review, check with `apple-health status --host-status available --weekly-review` and
  record with `apple-health prompted`.
- **User brings it up in chat:** if the user mentions a smart scale or an unrecorded gym workout,
  use Apple Health directly if connected, or offer to connect it once.
- **Record the user's answer:** run `apple-health set --status connected`,
  `apple-health set --status declined` (stops future invitations), or
  `apple-health set --status deferred` (waits at least 14 days, at most two invitations total).
