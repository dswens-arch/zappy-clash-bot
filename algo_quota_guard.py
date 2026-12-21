"""
algo_quota_guard.py
--------------------
Circuit breaker for AlgoNode's daily free-tier quota.

Problem this solves: AlgoNode's free tier counts FAILED requests against
your daily quota too. Once you cross the daily cap, every retry across
every system (Spark Jobs, Spark Office, Clash, GP) keeps hitting AlgoNode,
getting another 403, and burning more quota that never recovers until the
next day's reset — turning one bad morning into an all-day lockout.

This module gives every Algorand call site a single, cheap check before
it touches AlgoNode at all: "are we already known to be quota-blocked?"
That check hits Supabase, not AlgoNode, so it costs nothing against the
budget we're trying to protect. If we're blocked, skip the AlgoNode call
entirely instead of adding to the pile.

The block is stored in Supabase (not in-memory) so it survives Railway
restarts/redeploys and is shared across every cog/process in the bot.

Setup — run once in Supabase SQL editor:

    create table if not exists algo_quota_state (
        id integer primary key default 1,
        blocked_until timestamptz,
        last_error text,
        updated_at timestamptz default now()
    );
    insert into algo_quota_state (id) values (1) on conflict (id) do nothing;

Usage at any Algorand call site:

    from algo_quota_guard import is_quota_blocked, mark_quota_exceeded

    if is_quota_blocked():
        raise RuntimeError("Algorand API quota exceeded — try again later.")

    try:
        ...  # the real algod/indexer call
    except Exception as e:
        if _looks_like_quota_error(e):
            mark_quota_exceeded()
        raise
"""

import threading
import time
from datetime import datetime, timezone, timedelta, date

_ROW_ID = 1

# How long to stay blocked once we confirm a real quota-exceeded 403.
# AlgoNode's quota resets daily; 6 hours is a safe middle ground that
# avoids re-testing constantly while not waiting a full day unnecessarily.
DEFAULT_BLOCK_HOURS = 6

# Warn once we cross this fraction of AlgoNode's stated 200K/day cap.
# This only counts calls our own bot code makes (payouts, wallet lookups)
# — it can't see Discord's own embed-image fetches, so real usage may be
# higher than this counter shows. Treat it as an early-warning floor,
# not a precise total.
WARNING_THRESHOLD = 150_000

# Local (per-process) cache of the last Supabase read, so a burst of many
# calls in the same second doesn't each round-trip to Supabase. This is
# just an optimization — Supabase reads are free relative to the problem
# we're solving, this just avoids hammering Supabase itself under load.
_local_cache = {"blocked_until": None, "checked_at": None}
# Was 30s. A block is almost always set by this same process
# (mark_quota_exceeded updates the cache at once), so a longer TTL only
# delays picking up a block set from outside the bot.
_LOCAL_CACHE_TTL_SECONDS = 120

# record_call() used to read AND write algo_quota_state on every single
# Algorand request -- two Supabase round trips per request, which on a
# busy day (payout runs, 5-second payment pollers) was by far the bot's
# biggest source of database IO. Calls are now counted in memory and
# added to the row in one read+write at most every FLUSH_EVERY_SECONDS
# or FLUSH_EVERY_CALLS calls. A crash loses at most that many uncounted
# calls, which is fine for an early-warning counter.
FLUSH_EVERY_SECONDS = 60
FLUSH_EVERY_CALLS = 500
_pending_calls = 0
_last_flush = time.monotonic()
_count_lock = threading.Lock()
_flush_lock = threading.Lock()
# Set when a flush crosses WARNING_THRESHOLD, so pop_warning_if_due only
# reads Supabase when there may be something to send (plus once at boot,
# in case a warning was left pending before a restart).
_warning_maybe_due = True


def _quota_error_text(e: Exception) -> str:
    """Best-effort extraction of an exception's message text for matching."""
    return str(e).lower()


def looks_like_quota_error(e: Exception) -> bool:
    """
    True if this exception is AlgoNode's daily-quota 403, not some other
    403/error (bad auth, real IP ban, network blip, etc). We only want to
    trip the breaker for the specific error we've confirmed AlgoNode sends:
    'Daily free API quota exceeded.'
    """
    # Algod/indexer clients often surface the 403 as a bare "HTTP Error 403:
    # Forbidden" with the response body (the "quota exceeded" text) dropped, so
    # matching on the words alone missed it and the payout loops kept retrying
    # every pass, each failed request counting against the quota again. The
    # indexer lookup already treats any 403 as the quota block; do the same
    # here: check the status code first, then fall back to the message text.
    for attr in ("code", "status_code", "status"):
        if getattr(e, attr, None) == 403:
            return True
    text = _quota_error_text(e)
    return (
        "quota exceeded" in text
        or ("403" in text and ("quota" in text or "forbidden" in text))
    )


def is_quota_blocked() -> bool:
    """
    Returns True if we're currently inside a known quota-block window.
    Fails OPEN (returns False) on any Supabase error, so a Supabase hiccup
    never blocks real Algorand traffic — this breaker should only ever
    make things safer, never add a new failure mode of its own.
    """
    now = datetime.now(timezone.utc)

    if _local_cache["checked_at"] is not None:
        age = (now - _local_cache["checked_at"]).total_seconds()
        if age < _LOCAL_CACHE_TTL_SECONDS:
            blocked_until = _local_cache["blocked_until"]
            return blocked_until is not None and now < blocked_until

    try:
        from database import get_supabase
        db = get_supabase()
        row = (
            db.table("algo_quota_state")
            .select("blocked_until")
            .eq("id", _ROW_ID)
            .single()
            .execute()
            .data
        )
        blocked_until = None
        if row and row.get("blocked_until"):
            blocked_until = datetime.fromisoformat(row["blocked_until"].replace("Z", "+00:00"))

        _local_cache["blocked_until"] = blocked_until
        _local_cache["checked_at"] = now

        return blocked_until is not None and now < blocked_until

    except Exception as e:
        print(f"[algo_quota_guard] check failed, failing open (not blocking): {e}")
        return False


def mark_quota_exceeded(hours: int = DEFAULT_BLOCK_HOURS, detail: str = ""):
    """
    Call this the moment ANY call site actually confirms AlgoNode's
    quota-exceeded 403. Every other call site across every cog will start
    skipping AlgoNode immediately (within _LOCAL_CACHE_TTL_SECONDS) instead
    of piling on more failed requests.
    """
    now = datetime.now(timezone.utc)
    # Nodely's free quota is counted per external IP and refreshes at 00:00 UTC
    # ("all requests are rejected until 00:00 UTC", nodely.io/docs/free/policy).
    # A fixed 6h block set mid-morning expires BEFORE the reset, so the bot
    # re-tests, re-trips, and stays down for another 6h (and failed requests
    # still count against the quota). Block until the real reset instead.
    next_reset = (now + timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
    if "daily free api quota" in (detail or "").lower():
        blocked_until = next_reset
    else:
        blocked_until = min(now + timedelta(hours=hours), next_reset)

    try:
        import algo_call_audit
        algo_call_audit.print_summary("quota block tripped")
    except Exception:
        pass

    _local_cache["blocked_until"] = blocked_until
    _local_cache["checked_at"] = datetime.now(timezone.utc)

    try:
        from database import get_supabase
        db = get_supabase()
        db.table("algo_quota_state").upsert({
            "id": _ROW_ID,
            "blocked_until": blocked_until.isoformat(),
            "last_error": detail or "Daily free API quota exceeded",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).execute()
        print(f"[algo_quota_guard] Quota exceeded — blocking all Algorand calls until {blocked_until.isoformat()}")
    except Exception as e:
        print(f"[algo_quota_guard] failed to persist block to Supabase (local block still active): {e}")


def clear_quota_block():
    """Manual override — call from a console/admin command if you confirm
    quota has actually reset before the block window naturally expires."""
    _local_cache["blocked_until"] = None
    _local_cache["checked_at"] = datetime.now(timezone.utc)
    try:
        from database import get_supabase
        db = get_supabase()
        db.table("algo_quota_state").upsert({"id": _ROW_ID, "blocked_until": None}).execute()
        print("[algo_quota_guard] Block cleared manually.")
    except Exception as e:
        print(f"[algo_quota_guard] failed to clear block in Supabase: {e}")


# ---------------------------------------------------------------------------
# Daily request counter — early warning before the wall, not after
# ---------------------------------------------------------------------------
# NOTE: this only counts calls made from THIS bot's Python code (payouts,
# wallet lookups, etc). It cannot see Discord's own image-embed fetches
# against ipfs-pera.algonode.dev, which also count toward the same AlgoNode
# quota but happen server-side on Discord's end, invisible to us. Real
# daily usage is likely higher than this number shows.

def record_call():
    """
    Call this once per real AlgoNode request attempt (right before making
    it, so failed attempts are counted too — matching how AlgoNode itself
    bills against your quota). Resets automatically at UTC midnight.
    Counted in memory and flushed to Supabase in batches (see
    FLUSH_EVERY_SECONDS). Never blocks or fails the real call.
    """
    global _pending_calls
    with _count_lock:
        _pending_calls += 1
        due = (_pending_calls >= FLUSH_EVERY_CALLS
               or time.monotonic() - _last_flush >= FLUSH_EVERY_SECONDS)
    if due:
        flush_call_count()


def flush_call_count():
    """
    Adds the calls counted in memory to algo_quota_state (one read + one
    write). Sets needs_warning=True the first time today's count crosses
    WARNING_THRESHOLD, so the Discord-side watcher can DM you. Called from
    record_call() and from the 2-minute quota_warning_watcher, so a
    quiet spell still gets its last few calls written. Fails silently.
    """
    global _pending_calls, _last_flush, _warning_maybe_due
    if not _flush_lock.acquire(blocking=False):
        return                       # another thread is already flushing
    try:
        with _count_lock:
            n = _pending_calls
            _pending_calls = 0
            _last_flush = time.monotonic()
        if n <= 0:
            return
        try:
            from database import get_supabase
            db = get_supabase()
            today = date.today().isoformat()

            row = (
                db.table("algo_quota_state")
                .select("request_count, count_date, needs_warning")
                .eq("id", _ROW_ID)
                .single()
                .execute()
                .data
            ) or {}

            if row.get("count_date") != today:
                new_count = n
                needs_warning = False
                reset_fields = {"warning_sent": False}
            else:
                new_count = (row.get("request_count") or 0) + n
                needs_warning = row.get("needs_warning") or False
                reset_fields = {}

            crossed_now = (not needs_warning) and new_count >= WARNING_THRESHOLD
            if crossed_now:
                needs_warning = True
                _warning_maybe_due = True

            db.table("algo_quota_state").upsert({
                "id": _ROW_ID,
                "request_count": new_count,
                "count_date": today,
                "needs_warning": needs_warning,
                **reset_fields,
            }).execute()

        except Exception as e:
            with _count_lock:
                _pending_calls += n      # keep them for the next flush
            print(f"[algo_quota_guard] call-count flush failed (non-fatal): {e}")
    finally:
        _flush_lock.release()


def pop_warning_if_due() -> int | None:
    """
    Checked periodically from bot.py (Discord side, since only it can send
    a DM). Returns today's request count if a warning is due and hasn't
    been sent yet, and immediately clears the flag so it only fires once.
    Returns None if no warning is due.
    """
    global _warning_maybe_due
    if not _warning_maybe_due:
        return None                  # nothing crossed the threshold since we last looked
    try:
        from database import get_supabase
        db = get_supabase()
        row = (
            db.table("algo_quota_state")
            .select("request_count, needs_warning, warning_sent")
            .eq("id", _ROW_ID)
            .single()
            .execute()
            .data
        )
        _warning_maybe_due = False
        if not row or not row.get("needs_warning") or row.get("warning_sent"):
            return None

        count = row.get("request_count") or 0
        db.table("algo_quota_state").update({"warning_sent": True}).eq("id", _ROW_ID).execute()
        return count

    except Exception as e:
        print(f"[algo_quota_guard] pop_warning_if_due failed (non-fatal): {e}")
        return None
