"""Task decisions are separate from page signals and browser effects."""
from dataclasses import dataclass
from enum import Enum


class Decision(str, Enum):
    OBSERVE = "observe"
    VERIFY = "verification"
    MANUAL = "manual"
    READ = "read"
    RETURN = "review_only"
    HOLD = "uncertain"


@dataclass
class Recovery:
    pending: Decision = Decision.OBSERVE
    failed_config: str = ""

    def decide(self, reason, enabled, config):
        if reason.startswith("captcha:") or "检测到验证码或安全验证" in reason:
            return Decision.VERIFY
        if not enabled or not reason.startswith("quiz:"):
            return Decision.MANUAL
        if self.pending in (Decision.RETURN, Decision.HOLD):
            return self.pending
        if self.pending == Decision.MANUAL and config == self.failed_config:
            return Decision.MANUAL
        return Decision.READ

    def failed(self, result, config):
        self.failed_config = config
        if result.get("review_pending"):
            self.pending = Decision.RETURN
        elif result.get("submit_pending"):
            self.pending = Decision.HOLD
        elif result.get("retry_read"):
            self.pending = Decision.READ
        else:
            self.pending = Decision.MANUAL


class ActionLimit(RuntimeError):
    pass


class ActionGate:
    LIMITS = {"notice": 3, "return": 2, "submit": 1, "play": 3, "lesson": 2}

    def __init__(self, checkpoint, emit):
        self.checkpoint = checkpoint
        self.emit = emit
        self.counts = {}

    def available(self, name):
        return self.counts.get(name, 0) < self.LIMITS[name]

    def execute(self, name, operation):
        self.checkpoint()
        count = self.counts.get(name, 0)
        if not self.available(name):
            raise ActionLimit(name)
        self.counts[name] = count + 1
        self.emit(name)
        return operation()


class PlaybackRecovery:
    """Closing an overlay and observing forward playback are separate confirmations."""
    def __init__(self, checkpoint, emit):
        self.gate = ActionGate(checkpoint, emit)
        self.baseline = None
        self.next_attempt = 0
        self.deadline = None

    def observe(self, video, now, play):
        position = float(video.get("ct") or 0)
        if video.get("ended"):
            return "ended"
        if self.baseline is None:
            self.baseline = position
            self.deadline = now + 15
        elif not video.get("paused") and position > self.baseline + 0.05:
            return "advancing"
        if now >= self.deadline:
            return "stalled"
        if video.get("paused") and now >= self.next_attempt and self.gate.available("play"):
            self.next_attempt = now + 2
            self.gate.execute("play", play)
        return "waiting"
