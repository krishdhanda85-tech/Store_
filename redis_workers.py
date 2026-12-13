"""
Redis outbox workers.

The outbox table (broadcasts, ticket replies, promo DMs ...) used to be sent one message at a time by a
single job. With REDIS_URL set, the job only *claims* rows from SQLite and pushes them into a Redis list;
REDIS_WORKERS (default 10) async workers pull from that list and send in parallel, paced to
OUTBOX_RATE_PER_SEC (default 28, Telegram allows ~30/s per bot).

- No REDIS_URL, or Redis unreachable  -> the old single-job sending is used, nothing breaks.
- Reliable queue: a worker moves a message to a "proc" list while sending and removes it afterwards.
  If the bot restarts mid-send, leftovers in "proc" are put back in the queue on startup
  (at-least-once: in a rare crash a customer can get one message twice, never zero).
- Workers live inside the same service/process (the SQLite volume can only be mounted once).
"""
import asyncio
import json
import logging
import os
import time

log = logging.getLogger(__name__)

REDIS_URL = os.getenv("REDIS_URL", "").strip()
WORKERS = max(1, int(os.getenv("REDIS_WORKERS", "10") or 10))
RATE = max(1.0, float(os.getenv("OUTBOX_RATE_PER_SEC", "28") or 28))

_client = None


def enabled():
    return bool(REDIS_URL)


def client():
    global _client
    if not REDIS_URL:
        return None
    if _client is None:
        import redis.asyncio as aioredis
        _client = aioredis.from_url(REDIS_URL, decode_responses=True,
                                    socket_connect_timeout=5, health_check_interval=30)
    return _client


def _q(tid):
    return f"outbox:{tid}:queue"


def _p(tid):
    return f"outbox:{tid}:proc"


class _Pace:
    """One shared speed limit for all workers of a bot."""
    def __init__(self, rate):
        self.gap = 1.0 / rate
        self.next = 0.0
        self.lock = asyncio.Lock()

    async def wait(self):
        async with self.lock:
            now = time.monotonic()
            start = max(now, self.next)
            self.next = start + self.gap
            if start > now:
                await asyncio.sleep(start - now)

    def pause(self, seconds):
        self.next = max(self.next, time.monotonic() + seconds)


async def enqueue(tid, rows):
    """Push claimed outbox rows (dicts) to Redis. Returns False if it failed (caller sends them itself)."""
    r = client()
    if r is None or not rows:
        return False
    try:
        # LPUSH + pop from the right end = oldest message first
        await r.lpush(_q(tid), *[json.dumps(x, default=str) for x in rows])
        return True
    except Exception:
        log.exception("could not push outbox messages to Redis; sending them directly")
        return False


def _retry_seconds(e):
    ra = getattr(e, "retry_after", 5)
    try:
        return float(ra.total_seconds()) if hasattr(ra, "total_seconds") else float(ra)
    except Exception:
        return 5.0


async def _worker(tid, deliver, app, pace):
    r = client()
    q, p = _q(tid), _p(tid)
    while True:
        try:
            raw = await r.blmove(q, p, 5, "RIGHT", "LEFT")
            if raw is None:
                continue
            row = json.loads(raw)
            await pace.wait()
            try:
                await deliver(app, row)
            except asyncio.CancelledError:
                raise            # stays in "proc"; put back on the next start
            except Exception as e:
                if type(e).__name__ == "RetryAfter":
                    wait = _retry_seconds(e) + 1
                    pace.pause(wait)
                    await r.rpush(q, raw)      # back to the front of the line
                    log.warning("Telegram asked to slow down; pausing %.0fs", wait)
                else:
                    log.exception("outbox worker: delivery crashed for message %s", row.get("id"))
            await r.lrem(p, 1, raw)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("outbox worker error (Redis?)")
            await asyncio.sleep(2)


async def start(app, tid, deliver, workers=None):
    """Start the worker pool for one shop's bot. Returns True when Redis is usable."""
    if not enabled():
        return False
    n = workers or WORKERS
    try:
        r = client()
        await r.ping()
        q, p = _q(tid), _p(tid)
        moved = 0
        while await r.lmove(p, q, "LEFT", "RIGHT"):     # messages that were mid-send when we stopped
            moved += 1
        if moved:
            log.info("shop %s: %d unsent outbox messages put back in the queue", tid, moved)
    except Exception:
        log.exception("Redis is not reachable - outbox keeps using direct sending")
        return False
    pace = _Pace(RATE)
    app.bot_data["redis_tasks"] = [asyncio.create_task(_worker(tid, deliver, app, pace),
                                                       name=f"outbox-{tid}-{i}") for i in range(n)]
    app.bot_data["redis_ok"] = True
    log.info("shop %s: %d Redis outbox workers running (%.0f msg/s max)", tid, n, RATE)
    return True


async def stop(app):
    app.bot_data["redis_ok"] = False
    tasks = app.bot_data.pop("redis_tasks", [])
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
