"""Per-worker capacity and database circuit breaker. Never queue behind a slow DB."""
from contextlib import contextmanager
from threading import Lock
from time import monotonic

import psycopg


class Busy(Exception):
    pass


class Gate:
    def __init__(self, limit):
        if not 1 <= limit <= 128:
            raise ValueError("Expected concurrency limit between 1 and 128")
        self.limit = limit
        self.lock = Lock()
        self.active = self.failures = self.generation = 0
        self.retry_at = 0

    @contextmanager
    def slot(self):
        with self.lock:
            if self.active >= self.limit:
                raise Busy("capacity")
            if monotonic() < self.retry_at:
                raise Busy("cooldown")
            probe = bool(self.retry_at)
            if probe:
                self.retry_at = float("inf")
            generation = self.generation
            self.active += 1
        failed = False
        try:
            yield
        except psycopg.OperationalError:
            failed = True
            raise
        finally:
            with self.lock:
                self.active -= 1
                if generation == self.generation:
                    self.failures = self.failures + 1 if failed else 0
                    if failed and (probe or self.failures >= 3):
                        self.retry_at = monotonic() + 5
                        self.generation += 1
                    elif probe:
                        self.retry_at = 0
