"""Scenario and turn definitions."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional


@dataclass
class Turn:
    kind: str                      # "user" (a chat message), "job" (a scheduled job fires), "webhook"
    text: str = ""                 # the user's message ({{A}}, {{TZ}} placeholders allowed)
    history: object = ""           # earlier messages of the same conversation, shown before `text`:
                                   # a string, or fn(ctx) -> str built from the turns played so far
    job: str = ""                  # host job id for job and webhook turns
    body: Optional[dict] = None    # webhook request body
    new_conversation: bool = False  # a user turn that starts a new chat instead of continuing
    after: Optional[Callable] = None   # harness action after the turn: fn(ctx, record)


@dataclass
class Scenario:
    id: str
    title: str
    summary: str                   # one line for the README table: what it checks
    local_time: str                # the local time the scenario happens at (HH:MM)
    build: Callable                # fn(ctx) -> writes fixture and workspace files
    turns: list
    checks: list = field(default_factory=list)
    judge: list = field(default_factory=list)
    facts: Callable = None         # fn(ctx) -> text for the judge
    channel: str = "chat"
    tier: str = "none"             # host trigger tier: webhook | timer | cron | none
    bridge: str = "none"           # none | paired | fresh
    token: str = "file"            # file (saved after pairing) | none (lost)
    watch_lang: str = "zht"
    watch_units: Optional[str] = None  # paired: the distance unit the watch reports ("statute": miles)
    setup_verified: bool = True    # paired: the first scheduled run already reported (a user set up earlier)
    setup: Optional[dict] = None   # saved PacePal setup before the run: channel, trigger, wake, services
    seed_jobs: bool = False        # host jobs exist for every required trigger of `setup`
    extra_jobs: list = field(default_factory=list)
    can_create_jobs: bool = True   # the assistant may create host jobs
    can_delete_jobs: bool = True   # it may delete and change (update, pause) existing jobs
    tz_env: bool = True            # the host already exports GARMIN_BRIEF_TZ
    garmin_log: bool = False       # log each read of the Garmin snapshot (host/garmin/reads.jsonl)
    secrets: Optional[Callable] = None  # fn(ctx) -> {NAME: value} the user saved in the host's Secrets
    env: Optional[Callable] = None  # fn(ctx) -> {NAME: value} more host environment (harness settings)
    journal_env: bool = True
    plan: bool = False
    prep: Optional[Callable] = None  # fn(ctx) after pairing and setup, before the first turn
    tags: tuple = ()
    tolerance_min: int = 30        # the run's local time lies within this many minutes of local_time
    keep_between: tuple = ("00:30", "23:30")  # local times inside which the expected behaviour holds
    window_reason: str = ""        # the cutoffs and events that bound keep_between
