"""Miles for a user whose watch is set to them.

Garmin, the plan file and every calculation stay metric. The watch reports its distance unit and its pace
unit on each sync and Wrist Bridge passes them on as ``watch_units`` and ``watch_pace_units``; face_update
keeps the last ones, so a chat run that reads no Bridge status knows them too. Where one is ``statute``, a
result gets miles next to each metric field and one `units` line for the agent. On a metric or unknown
watch nothing is added.
"""
from __future__ import annotations

from typing import NamedTuple

KM_PER_MI = 1.609344
# Shorter repeats stay in metres: they are track distances in miles countries too.
MIN_MILES_M = 1600
_PER_KM, _KM, _M = "_sec_per_km", "_km", "distance_m"


class Units(NamedTuple):
    """Whether distances and paces are in miles; the watch sets the two apart."""
    distance: bool = False
    pace: bool = False


METRIC = Units()


def from_watch(distance, pace=None):
    """Units from the reported settings; pace follows distance until the watch reports its own."""
    return Units(distance == "statute", (distance if pace is None else pace) == "statute")


def note(units):
    """What the agent is told about the units."""
    distance = "distances in miles (`5.1mi`)" if units.distance else "distances in kilometres"
    pace = "paces per mile (`8:20/mi`)" if units.pace else "paces per kilometre"
    return (f"The watch's unit settings: write {distance} and {pace}. Take miles from the fields ending in `_mi`. "
            "Repeats shorter than a mile stay in metres. A plan's own text (`watch_plan`, `title`) may be in other "
            "units: convert it, or leave the number out when its unit is unclear.")


def pace_per_mile(sec_per_km):
    secs = int(round(float(sec_per_km) * KM_PER_MI))
    return f"{secs // 60}:{secs % 60:02d}"


def _with_miles(value, units, planned=False):
    """(value with its mile fields, whether it has any). `planned`: inside a workout's steps."""
    if isinstance(value, list):
        items = [_with_miles(item, units, planned) for item in value]
        return [item for item, _ in items], any(found for _, found in items)
    if not isinstance(value, dict):
        return value, False
    out, found = {}, False
    for key, item in value.items():
        out[key], inner = _with_miles(item, units, planned or key == "steps")
        found = found or inner
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            continue
        if key.endswith(_PER_KM):
            if not units.pace:
                continue
            out[key[:-len(_PER_KM)] + "_per_mi"] = pace_per_mile(item)
        elif not units.distance:
            continue
        elif key.endswith(_KM):
            out[key[:-len(_KM)] + "_mi"] = round(item / KM_PER_MI, 2)
        elif key == _M and (item >= MIN_MILES_M or not planned):
            out["distance_mi"] = round(item / 1000 / KM_PER_MI, 2)
        else:
            continue
        found = True
    return out, found


def localize(result, units):
    """A command's result with miles for the agent, when the watch is set to them. A run's tasks carry
    the note in their evidence, any other result at its top when it has a distance or a pace."""
    if not any(units) or not isinstance(result, dict):
        return result
    if isinstance(result.get("tasks"), list):
        return dict(result, tasks=[dict(task, evidence=dict(_with_miles(task["evidence"], units)[0], units=note(units)))
                                   for task in result["tasks"]])
    out, found = _with_miles(result, units)
    return dict(out, units=note(units)) if found else result
