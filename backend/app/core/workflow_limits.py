"""In-process sliding-window throttling for expensive or sensitive actions.

The limiter is intentionally per-process: it is a safety valve, not a
distributed quota. Two calling styles are supported:

* ``retry_after`` checks *and* records an attempt (legacy behaviour used by
  uploads and investigations).
* ``blocked_for`` only checks, so authentication can record failures alone and
  still clear the window after a successful sign-in.
"""

from collections import deque
from math import ceil
from threading import Lock
from time import monotonic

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


workflow_limiter = WorkflowLimiter()
