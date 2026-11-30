import time
from collections import deque


class SlidingWindowLimiter:
    def __init__(self, window_s: float = 60.0, sweep_threshold: int = 10_000):
        self._window = window_s
        self._sweep_threshold = sweep_threshold
        self._hits: dict[str, deque[float]] = {}

    def _prune(self, hits: deque[float], now: float) -> None:
        while hits and hits[0] <= now - self._window:
            hits.popleft()

    def _sweep(self, now: float) -> None:
        for key in list(self._hits):
            self._prune(self._hits[key], now)
            if not self._hits[key]:
                del self._hits[key]

    def _window_hits(self, key: str) -> tuple[deque[float], float]:
        now = time.monotonic()
        if len(self._hits) > self._sweep_threshold:
            self._sweep(now)
        hits = self._hits.setdefault(key, deque())
        self._prune(hits, now)
        return hits, now

    def check(self, key: str, limit: int) -> float | None:
        """Return seconds to wait if the limit is reached, without recording a hit."""
        hits, now = self._window_hits(key)
        return max(1.0, hits[0] + self._window - now) if len(hits) >= limit else None

    def record(self, key: str) -> None:
        hits, now = self._window_hits(key)
        hits.append(now)

    def hit(self, key: str, limit: int) -> float | None:
        wait = self.check(key, limit)
        if wait is None:
            self.record(key)
        return wait
