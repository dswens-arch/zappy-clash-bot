"""
poll_gate.py
------------
Decides when a background loop actually needs to read Supabase.

Several loops (VoltBall kickoffs/recaps/resolution, the auction checker,
the Chain Lightning worker) used to run the same "is anything due?" query
every 20-60 seconds, all day, even when nothing was scheduled for days.
On a small Supabase plan that burns the disk IO budget, and once it's
gone every read times out at once (Dec 17 and Dec 21, 2026).

A PollGate lets the loop keep its fast tick (so timing stays exact when
something IS due) while only touching the database when:
  * the next known due time has arrived,
  * nothing is known and MAX_IDLE has passed (catches rows added from
    outside the bot, e.g. the Supabase SQL editor),
  * something in this process changed the rows and called wake(), or
  * the backoff after a failed read has passed (20s, 40s, 80s ... up to
    MAX_BACKOFF), instead of retrying every 20s while the database is
    struggling and making it worse.

Each loop's query asks for rows due up to MAX_IDLE ahead, processes the
ones due now, and hands the earliest future time to schedule().
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

DEFAULT_MAX_IDLE = timedelta(minutes=10)
DEFAULT_BASE_BACKOFF = timedelta(seconds=20)
DEFAULT_MAX_BACKOFF = timedelta(minutes=10)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def parse_ts(value) -> datetime | None:
    """Supabase timestamp string -> aware datetime (None if empty/unparseable)."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class PollGate:
    def __init__(self, name: str, max_idle: timedelta = DEFAULT_MAX_IDLE,
                 base_backoff: timedelta = DEFAULT_BASE_BACKOFF,
                 max_backoff: timedelta = DEFAULT_MAX_BACKOFF):
        self.name = name
        self.max_idle = max_idle
        self.base_backoff = base_backoff
        self.max_backoff = max_backoff
        self._lock = threading.Lock()
        self._next_at: datetime | None = None   # None = poll on the next tick
        self.failures = 0
        self.skipped = 0                         # ticks that didn't read
        self._wake_gen = 0                       # bumped by wake()
        self._read_gen = 0                       # _wake_gen when the current read started

    # ── asking ──────────────────────────────────────────────────────────────
    def ready(self, now: datetime | None = None) -> bool:
        now = now or _now()
        with self._lock:
            ok = self._next_at is None or now >= self._next_at
            if ok:
                self._read_gen = self._wake_gen
            else:
                self.skipped += 1
            return ok

    def horizon(self, now: datetime | None = None) -> datetime:
        """How far ahead the loop's query should look."""
        return (now or _now()) + self.max_idle

    @property
    def next_at(self) -> datetime | None:
        return self._next_at

    # ── telling ─────────────────────────────────────────────────────────────
    def wake(self):
        """Something changed in this process: read again on the next tick."""
        with self._lock:
            self._wake_gen += 1
            self._next_at = None

    def schedule(self, next_due: datetime | None, now: datetime | None = None):
        """A read succeeded. next_due = earliest known future due time, if any."""
        now = now or _now()
        idle_until = now + self.max_idle
        with self._lock:
            self.failures = 0
            if self._wake_gen != self._read_gen:
                self._next_at = None             # woken mid-read: what we read may be stale
                return
            self._next_at = min(next_due, idle_until) if next_due else idle_until

    def failed(self, now: datetime | None = None) -> timedelta:
        """A read failed. Back off exponentially; returns the wait."""
        now = now or _now()
        with self._lock:
            self.failures += 1
            wait = min(self.base_backoff * (2 ** (self.failures - 1)), self.max_backoff)
            self._next_at = now + wait
            return wait


_registry: dict[str, PollGate] = {}
_registry_lock = threading.Lock()


def gate(name: str, **kwargs) -> PollGate:
    """Shared gate by name, so other modules can wake() it without imports in a circle."""
    with _registry_lock:
        g = _registry.get(name)
        if g is None:
            g = _registry[name] = PollGate(name, **kwargs)
        return g


def wake(*names: str):
    for n in names:
        gate(n).wake()


def earliest(times) -> datetime | None:
    vals = [t for t in times if t is not None]
    return min(vals) if vals else None
