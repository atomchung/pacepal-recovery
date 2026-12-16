"""Miles for a user whose watch is set to them.

Garmin, the plan file and every calculation stay metric. The watch reports its distance unit on each
sync and Wrist Bridge passes it on as ``watch_units``; face_update keeps the last one, so a chat run that
reads no Bridge status knows it too. When it is ``statute``, a result gets miles next to each metric
field and one `units` line for the agent. On a metric or unknown watch nothing is added.
"""
from __future__ import annotations

KM_PER_MI = 1.609344
# Shorter repeats stay in metres: they are track distances in miles countries too.
MIN_MILES_M = 1600
NOTE = ("The watch is set to miles: write distances in miles (`5.1mi`) and paces per mile (`8:20/mi`), taken "
        "from the fields ending in `_mi`. Repeats shorter than a mile stay in metres.")
_PER_KM, _KM, _M = "_sec_per_km", "_km", "distance_m"


def miles(units):
    return units == "statute"


def pace_per_mile(sec_per_km):
    secs = int(round(float(sec_per_km) * KM_PER_MI))
    return f"{secs // 60}:{secs % 60:02d}"


def _with_miles(value):
    """(value with its mile fields, whether it has any)."""
    if isinstance(value, list):
        items = [_with_miles(item) for item in value]
        return [item for item, _ in items], any(found for _, found in items)
    if not isinstance(value, dict):
        return value, False
    out, found = {}, False
    for key, item in value.items():
        out[key], inner = _with_miles(item)
        found = found or inner
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            continue
        if key.endswith(_PER_KM):
            out[key[:-len(_PER_KM)] + "_per_mi"] = pace_per_mile(item)
        elif key.endswith(_KM):
            out[key[:-len(_KM)] + "_mi"] = round(item / KM_PER_MI, 2)
        elif key == _M and item >= MIN_MILES_M:
            out["distance_mi"] = round(item / 1000 / KM_PER_MI, 2)
        else:
            continue
        found = True
    return out, found


def localize(result, units):
    """A command's result with miles for the agent, when the watch is set to them. A run's tasks carry
    the note in their evidence, any other result at its top when it has a distance or a pace."""
    if not miles(units) or not isinstance(result, dict):
        return result
    if isinstance(result.get("tasks"), list):
        return dict(result, tasks=[dict(task, evidence=dict(_with_miles(task["evidence"])[0], units=NOTE))
                                   for task in result["tasks"]])
    out, found = _with_miles(result)
    return dict(out, units=NOTE) if found else result
