"""Local, bounded observations. A stable sample never authorizes an action by itself."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from math import ceil, isfinite


@dataclass(frozen=True)
class Timing:
    minimum: float
    maximum: float
    gap: float = 1.0

    def __post_init__(self):
        if not (0 < self.minimum <= self.maximum and self.gap > 0 and
                all(map(isfinite, (self.minimum, self.maximum, self.gap)))):
            raise ValueError("Invalid observation interval")


TIMINGS = {
    "card": Timing(0.3, 0.9),
    "catalog": Timing(0.35, 1.2, 2.0),
    "field": Timing(0.45, 1.0),
    "field_pending": Timing(1.5, 2.0),
    "sheet": Timing(0.25, 0.9),
    "sheet_pending": Timing(1.2, 2.0),
    "notice": Timing(0.25, 0.6),
}


class StabilityWindow:
    def __init__(self, timing: Timing, interval=None):
        self.timing = timing
        self.interval = timing.minimum if interval is None else max(timing.minimum, min(interval, timing.maximum))
        self.history = deque(maxlen=32)
        self.changes = 0
        self.reset()

    def reset(self):
        self.since = self.last = self.key = None
        self.samples = 0

    def observe(self, key, now: float, *, ready=True) -> bool:
        if not isfinite(now):
            raise ValueError("Invalid observation time")
        if not ready:
            self.reset()
            self.history.append((now, "pending"))
            return False
        if self.last is None or not 0 <= now - self.last <= self.timing.gap or self.key != key:
            if self.last is not None and self.key != key:
                self.changes += 1
            self.since = now
            self.key = key
            self.samples = 0
        self.last = now
        self.samples += 1
        stable = self.samples >= 2 and now - self.since + 1e-9 >= self.interval
        self.history.append((now, "stable" if stable else "observing"))
        return stable


class ResponseTimes:
    """Per-engine, per-component history. Never retain page data or failed waits."""
    def __init__(self, mode="adaptive"):
        self.set_mode(mode)
        self.recent = {key: deque(maxlen=16) for key in TIMINGS}

    def set_mode(self, mode):
        self.mode = mode if mode in ("fast", "standard", "stable", "adaptive") else "adaptive"

    def record(self, component, seconds):
        if isfinite(seconds) and seconds >= 0:
            self.recent[component].append(seconds)

    def window(self, component):
        policy = TIMINGS[component]
        if self.mode != "adaptive":
            fraction = {"fast": 0, "standard": 0.35, "stable": 1}[self.mode]
            return StabilityWindow(policy, policy.minimum + (policy.maximum - policy.minimum) * fraction)
        samples = sorted(self.recent[component])
        if len(samples) < 3:
            return StabilityWindow(policy)
        typical = samples[ceil(len(samples) * 0.75) - 1]
        return StabilityWindow(policy, typical * 0.35)

    def observer(self, start):
        current = None
        window = None

        def observe(component, key, now):
            nonlocal current, window
            if component is None:
                current = window = None
                return False
            if current != component:
                current = component
                window = self.window(component)
            if not window.observe(key, now):
                return False
            self.record(component, window.since - start)
            return True

        return observe
