"""Sliding-window throttling for sensitive and expensive actions.

The application singleton uses persistent SQLite windows shared by workers.
The original in-memory class remains available for isolated/custom-clock tests.
"""

from collections import deque
from hashlib import sha256
from math import ceil
from threading import Lock
from time import monotonic, time
from uuid import uuid4

WINDOW_SECONDS = 60


class WorkflowLimiter:
    def __init__(self, clock=monotonic):
        self.clock = clock
        self.lock = Lock()
        self.requests: dict[tuple[str, str], deque[float]] = {}
        self.next_cleanup = 0.0

    def _prune(self, key: tuple[str, str], cutoff: float) -> deque[float]:
        times = self.requests.get(key)
        if times is None:
            return deque()
        while times and times[0] <= cutoff:
            times.popleft()
        if not times:
            self.requests.pop(key, None)
            return deque()
        return times

    def _cleanup(self, now: float, cutoff: float) -> None:
        if now < self.next_cleanup:
            return
        for key in list(self.requests.keys()):
            self._prune(key, cutoff)
        self.next_cleanup = now + 60

    def blocked_for(self, username: str, operation: str, limit: int) -> int:
        """Seconds remaining before the action is allowed again (0 when allowed)."""
        with self.lock:
            now = self.clock()
            cutoff = now - WINDOW_SECONDS
            self._cleanup(now, cutoff)
            times = self._prune((username, operation), cutoff)
            if len(times) >= limit:
                return max(1, ceil(times[0] + WINDOW_SECONDS - now))
            return 0

    def record(self, username: str, operation: str, limit: int) -> int:
        """Record one attempt; return seconds to wait if the budget is spent."""
        with self.lock:
            now = self.clock()
            cutoff = now - WINDOW_SECONDS
            self._cleanup(now, cutoff)
            times = self._prune((username, operation), cutoff)
            if len(times) >= limit:
                return max(1, ceil(times[0] + WINDOW_SECONDS - now))
            times.append(now)
            self.requests[(username, operation)] = times
            return 0

    def retry_after(self, username: str, operation: str, limit: int) -> int:
        """Check and record an attempt in one call."""
        return self.record(username, operation, limit)

    def clear(self, username: str, operation: str) -> None:
        with self.lock:
            self.requests.pop((username, operation), None)


class _PersistentEvents:
    """Compatibility reset hook for callers that previously cleared requests."""

    def clear(self):
        from app.core.workspace_store import transaction
        from app.core.migrations import ensure_schema_objects
        with transaction() as db:
            ensure_schema_objects(db, 9)
            db.execute("DELETE FROM rate_limit_events")


class SQLiteWorkflowLimiter:
    """Shared sliding windows, serialized across workers by BEGIN IMMEDIATE.

    Login reserves both IP and account budgets before password verification;
    successful reservations are removed, failed ones remain until expiry.
    This bounds concurrent attempts without a check/record race.
    """

    def __init__(self, clock=None):
        from time import time
        self.clock = clock or time
        self.lock = Lock()  # legacy test/reset API; SQLite provides real locking
        self.requests = _PersistentEvents()

    def reserve(self, buckets: list[tuple[str, str, int]], *, record=True):
        from uuid import uuid4
        from app.core.workspace_store import transaction
        from app.core.migrations import ensure_schema_objects
        now = self.clock()
        with transaction() as db:
            ensure_schema_objects(db, 9)
            db.execute("DELETE FROM rate_limit_events WHERE at <= ?", (now - WINDOW_SECONDS,))
            retry = 0
            for bucket, operation, limit in buckets:
                if limit <= 0:
                    raise ValueError("Rate limit must be positive")
                count, oldest = db.execute(
                    "SELECT COUNT(*), MIN(at) FROM rate_limit_events WHERE bucket=? AND operation=?",
                    (bucket, operation),
                ).fetchone()
                if count >= limit:
                    retry = max(retry, max(1, ceil(oldest + WINDOW_SECONDS - now)))
            if retry or not record:
                return retry, []
            reservations = []
            for bucket, operation, _ in buckets:
                identifier = uuid4().hex
                db.execute("INSERT INTO rate_limit_events VALUES (?, ?, ?, ?)",
                           (identifier, bucket, operation, now))
                reservations.append(identifier)
            return 0, reservations

    def release(self, reservations):
        from app.core.workspace_store import transaction
        from app.core.migrations import ensure_schema_objects
        with transaction() as db:
            ensure_schema_objects(db, 9)
            db.executemany("DELETE FROM rate_limit_events WHERE id=?", [(item,) for item in reservations])

    def blocked_for(self, username, operation, limit):
        return self.reserve([(username, operation, limit)], record=False)[0]

    def record(self, username, operation, limit):
        return self.reserve([(username, operation, limit)])[0]

    retry_after = record

    def clear(self, username, operation):
        from app.core.workspace_store import transaction
        from app.core.migrations import ensure_schema_objects
        with transaction() as db:
            ensure_schema_objects(db, 9)
            db.execute("DELETE FROM rate_limit_events WHERE bucket=? AND operation=?", (username, operation))


class _RedisEvents:
    """Compatibility reset hook for callers that previously cleared requests."""

    def __init__(self, limiter: "RedisWorkflowLimiter"):
        self.limiter = limiter

    def clear(self):
        keys = list(self.limiter.client.scan_iter(match=REDIS_PREFIX + "*", count=500))
        if keys:
            self.limiter.client.delete(*keys)


REDIS_PREFIX = "compliance:limit:"
REDIS_RESERVE = """
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local record = ARGV[3] == '1'
local n = #KEYS
local retry = 0
for i = 1, n do
  local key = KEYS[i]
  local limit = tonumber(ARGV[3 + i])
  redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
  local count = redis.call('ZCARD', key)
  if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local wait = 1
    if oldest[2] then
      wait = math.ceil(tonumber(oldest[2]) + window - now)
      if wait < 1 then wait = 1 end
    end
    if wait > retry then retry = wait end
  end
end
if retry > 0 or not record then
  return {retry, {}}
end
local ids = {}
for i = 1, n do
  local member = ARGV[3 + n + i]
  redis.call('ZADD', KEYS[i], now, member)
  redis.call('EXPIRE', KEYS[i], window + 5)
  table.insert(ids, KEYS[i] .. '|' .. member)
end
return {0, ids}
"""


class RedisWorkflowLimiter:
    """Atomic multi-bucket windows shared by independent API replicas.

    ``reserve`` is one Lua script: prune, check every limit, then append every
    reservation or none. ``release`` removes the reservations owned by a
    successful login. A Redis outage fails the request rather than silently
    falling back to per-process quotas.
    """

    def __init__(self, url: str, clock=time):
        try:
            import redis
        except ImportError as error:
            raise RuntimeError(
                "redis is required for the Redis rate-limit backend. "
                "Install backend/requirements-scaling.txt."
            ) from error
        self.clock = clock
        self.lock = Lock()
        self.client = redis.Redis.from_url(url, decode_responses=True)
        try:
            self.client.ping()
        except Exception as error:
            raise RuntimeError("Redis rate-limit backend is unavailable") from error
        self.requests = _RedisEvents(self)

    @staticmethod
    def _key(bucket: str, operation: str) -> str:
        digest = sha256(f"{bucket}\x00{operation}".encode()).hexdigest()
        return REDIS_PREFIX + digest

    def reserve(self, buckets: list[tuple[str, str, int]], *, record=True):
        if any(limit <= 0 for _, _, limit in buckets):
            raise ValueError("Rate limit must be positive")
        now = self.clock()
        keys = [self._key(bucket, operation) for bucket, operation, _ in buckets]
        members = [uuid4().hex for _ in buckets]
        arguments = [now, WINDOW_SECONDS, "1" if record else "0"]
        arguments.extend(limit for _, _, limit in buckets)
        arguments.extend(members)
        result = self.client.eval(REDIS_RESERVE, len(keys), *keys, *arguments)
        retry = int(result[0])
        reservations = [str(item) for item in (result[1] or [])]
        return retry, reservations

    def release(self, reservations):
        if not reservations:
            return
        pipeline = self.client.pipeline(transaction=False)
        for item in reservations:
            key, _, member = item.rpartition("|")
            pipeline.zrem(key, member)
        pipeline.execute()

    def blocked_for(self, username, operation, limit):
        return self.reserve([(username, operation, limit)], record=False)[0]

    def record(self, username, operation, limit):
        return self.reserve([(username, operation, limit)])[0]

    retry_after = record

    def clear(self, username, operation):
        self.client.delete(self._key(username, operation))


def create_workflow_limiter():
    from app.core.config import settings

    if settings.rate_limit_backend == "redis":
        return RedisWorkflowLimiter(settings.redis_url)
    return SQLiteWorkflowLimiter()


workflow_limiter = create_workflow_limiter()
