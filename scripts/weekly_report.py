"""Portable weekly snapshot. Only the host receives its owner's projection, never the journal."""
import datetime as dt
import math


MIN_COMPARABLE_NIGHTS = 4


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def sleep_dates(week):
    """Map the night of each local date to the following morning, also across DST."""
    return [(dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat() for day in week]


def days_for(week, nights, activities, summaries, connected=None):
    """Activities are normalized seconds by local day. None denotes incomplete coverage."""
    days = []
    for day, wake in zip(week, sleep_dates(week)):
        if connected and day < connected:
            days.append(None)
            continue
        daily = summaries.get(day, {})
        sleep = nights.get(wake, {}).get("sleep_minutes")
        sessions = activities.get(day) if activities is not None else None
        known = sessions is not None and all(number(s) for _, s in sessions)
        days.append(dict(minutes=int(sum(s for _, s in sessions) / 60 + .5) if known else None,
                         activity="、".join(dict.fromkeys(name for name, _ in sessions or [])),
                         sleep=int(sleep + .5) if number(sleep) and sleep else None,
                         steps=daily.get("steps"), goal=daily.get("step_goal")))
    return days


def summarize(days):
    """Never count missing values as zero or days without a target as misses."""
    rows = [d for d in days if d]
    sleep = [d["sleep"] for d in rows if d["sleep"] is not None]
    minutes = [d["minutes"] for d in rows if d["minutes"] is not None]
    targets = [d for d in rows if d["steps"] is not None and (d["goal"] or 0) > 0]
    return dict(active=sum(m > 0 for m in minutes), ac=len(minutes),
                minutes=sum(minutes) if minutes else None, nights=len(sleep),
                sleep=int(sum(sleep) / len(sleep) + .5) if sleep else None,
                count=len(targets), hits=sum(d["steps"] >= d["goal"] for d in targets))


def report(week, now, nights, activities, summaries, connected=None):
    """Produce one replayable display record. Compare only adjacent weeks, never the last page seen."""
    previous = [(dt.date.fromisoformat(day) - dt.timedelta(days=7)).isoformat() for day in week]
    days = days_for(week, nights, activities, summaries, connected)
    a = summarize(days)
    b = summarize(days_for(previous, nights, activities, summaries, connected))
    delta = {key: a[key] - b[key] for key, coverage, minimum in
             (("minutes", "ac", 7), ("hits", "count", 7), ("sleep", "nights", MIN_COMPARABLE_NIGHTS))
             if min(a[coverage], b[coverage]) >= minimum}
    a["delta"] = delta
    headline, key, lead = "這週的紀錄", "", ""
    if a["count"]:
        headline, key = "步數達標", f'{a["hits"]} / {a["count"]} 天'
        extra = [name for name, d in zip("一二三四五六日", days)
                 if d and d["minutes"] == 0 and d["steps"] is not None and
                 (d["goal"] or 0) > 0 and d["steps"] >= d["goal"]]
        if extra:
            lead = "、".join("週" + n for n in extra) + "沒有運動紀錄，步數也達標了。"
        if delta.get("hits", 0) > 0:
            headline, key = "步數達標天數", f'比前週多 {delta["hits"]} 天'
    elif any(day and day["steps"] is not None for day in days):
        headline, key = "有步數紀錄", f'{sum(1 for day in days if day and day["steps"] is not None)} 天'
        lead = "缺少每日目標，這週只列步數。"
    elif a["active"]:
        headline, key = "有運動紀錄的日子", f'{a["active"]} 天'
    elif a["nights"]:
        headline, key = "睡眠有紀錄", f'{a["nights"]} 晚'
    else:
        lead = "目前沒有可用的運動、睡眠或步數達標紀錄。"
    if connected in week:
        headline, key = "第一份週回顧", "從週" + "一二三四五六日"[week.index(connected)] + "開始"
        lead = f'連線後共有 {len(week)-week.index(connected)} 天，灰色日期在連線前。'
    return dict(schemaVersion=1, weekStart=week[0], timeZone=str(now.tzinfo), asOf=now.isoformat(),
                days=days, summary=a, headline=headline, key=key, lead=lead,
                note="只計入有紀錄的日期。" if min(a["nights"], a["ac"], a["count"]) < 7 else "")


def comparable_run(runs, week, connected=None):
    """Most recent comparable effort on the same course. Expose evidence, not route identifiers."""
    runs = sorted((r for r in runs if not connected or r["day"] >= connected),
                  key=lambda r: r["day"], reverse=True)
    for run in runs:
        if run["day"] not in week:
            continue
        for prior in runs:
            if prior["day"] >= week[0] or prior["course"] != run["course"]:
                continue
            if abs(run["metres"] / prior["metres"] - 1) > .02 or abs(run["hr"] - prior["hr"]) > 3:
                continue
            pace, old = [round(r["seconds"] * 1000 / r["metres"]) for r in (run, prior)]
            if pace >= old:
                break
            return dict(headline="同一路線，這次每公里", key=f"快了 {old-pace} 秒",
                        lead=f'{prior["day"][5:]} 和 {run["day"][5:]} 的平均心率分別為 '
                             f'{round(prior["hr"])}、{round(run["hr"])} 下。'
                             f'每公里從 {old//60} 分 {old%60} 秒到 {pace//60} 分 {pace%60} 秒。')
    return {}
