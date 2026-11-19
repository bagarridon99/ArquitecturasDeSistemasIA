"""Circuit breaker: closed -> open -> half-open -> closed."""
import time
from collections import deque

from common import config

CLOSED, OPEN, HALF_OPEN = 0, 1, 2

DENIED, ALLOWED, PROBE = "denied", "allowed", "probe"


class CircuitBreaker:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self.state = CLOSED
        self._consecutive = 0
        self._window = deque(maxlen=config.BREAKER_WINDOW)
        self._opened_at = 0.0
        self._half_open_successes = 0
        self._probe_in_flight = False

    def allow(self) -> str:
        """DENIED while open; one probe at a time while half-open."""
        if self.state == OPEN:
            if self._clock() - self._opened_at < config.BREAKER_OPEN_SECONDS:
                return DENIED
            self.state = HALF_OPEN
            self._half_open_successes = 0
            self._probe_in_flight = False
        if self.state == HALF_OPEN:
            if self._probe_in_flight:
                return DENIED
            self._probe_in_flight = True
            return PROBE
        return ALLOWED

    def record(self, ok: bool, permit: str) -> None:
        if permit == PROBE:
            self._probe_in_flight = False
            if self.state != HALF_OPEN:
                return
            if not ok:
                self._open()
                return
            self._half_open_successes += 1
            if self._half_open_successes >= config.BREAKER_HALF_OPEN_SUCCESSES:
                self._close()
            return
        if self.state != CLOSED:
            return  # a call admitted before the breaker opened: ignore its result
        self._window.append(ok)
        self._consecutive = 0 if ok else self._consecutive + 1
        failures = self._window.count(False)
        if (self._consecutive >= config.BREAKER_CONSECUTIVE_FAILURES
                or (len(self._window) >= config.BREAKER_MIN_CALLS
                    and failures / len(self._window) >= config.BREAKER_ERROR_RATE)):
            self._open()

    def _open(self):
        self.state = OPEN
        self._opened_at = self._clock()
        self._probe_in_flight = False

    def _close(self):
        self.state = CLOSED
        self._consecutive = 0
        self._window.clear()
        self._probe_in_flight = False
