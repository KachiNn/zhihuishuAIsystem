"""Local per-attempt measurements. No question content, course identifiers or network addresses."""
from contextlib import contextmanager
import json
from time import perf_counter

STAGES = ("read", "solve", "write", "sheet", "submit", "result", "review")
METRICS = (*STAGES, "sent", "failed", "errors", "waiting", "confirm", "reviewed")


class RunReport:
    def __init__(self):
        self.values = {}
        self.stage = None
        self.start = perf_counter()

    def mark(self, stage):
        now = perf_counter()
        if self.stage:
            self.values[self.stage] = self.values.get(self.stage, 0) + round(1000 * (now - self.start))
        self.stage, self.start = stage, now

    def save(self, db, attempt, failure=None):
        if not attempt:
            return
        self.mark(None)
        try:
            with db._lock, db._connect() as conn:
                conn.execute("INSERT OR REPLACE INTO run_details(attempt_id,metrics,failure) VALUES (?,?,?)",
                             (attempt, json.dumps(self.values), failure))
        except Exception:
            # Measurement failure must never repeat a submission.
            return

    @contextmanager
    def follow(self, db, attempt, stage):
        self.mark(stage)
        try:
            yield
        except Exception as exc:
            self.save(db, attempt, None if type(exc).__name__ == "_Stopped" else self.stage)
            raise
        else:
            self.save(db, attempt)


def recent(db):
    with db._lock, db._connect() as conn:
        rows = conn.execute("""
            SELECT a.id,a.mode,a.status,a.total_questions,a.harvested_count,a.score_pct IS NOT NULL scored,
                   a.created_at,d.metrics,d.failure
            FROM quiz_attempts a LEFT JOIN run_details d ON d.attempt_id=a.id
            ORDER BY a.id DESC LIMIT 20
        """).fetchall()
    runs = []
    for row in rows:
        values = json.loads(row["metrics"] or "{}")
        metrics = {key: values[key] for key in METRICS if type(values.get(key)) is int and values[key] >= 0}
        failure = row["failure"] if row["failure"] in STAGES else None
        status = row["status"]
        if status in ("timeout", "error") or failure:
            state = "timeout" if status == "timeout" else "error"
        elif status in ("running", "stopped", "unavailable"):
            state = status
        elif row["harvested_count"] or metrics.get("reviewed") or status == "harvested":
            state = "reviewed"
        elif row["scored"]:
            state = "scored"
        elif status == "submitted":
            state = "submitted"
        else:
            state = "unknown"
        runs.append(dict(id=row["id"], time=row["created_at"], mode="mastery" if row["mode"] == "mastery" else "single",
                         state=state, stage=failure, metrics=metrics, total=row["total_questions"],
                         saved=row["harvested_count"], scored=bool(row["scored"])))
    return dict(schema="zhs-runs-1", runs=runs)
