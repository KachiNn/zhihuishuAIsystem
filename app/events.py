from __future__ import annotations

import asyncio
import re
import threading
from collections import deque
from pathlib import Path
from time import monotonic
from typing import Any, Deque, Dict, List, Optional, Set
from fastapi import WebSocket

from app.config import DB_PATH, LOGS_DIR
from app.db import Database, utc_now_str

_SECRET_PATTERNS = (
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s\"',;]+"), r"\1***"),
    (re.compile(r"(?i)(\b(?:api[_-]?key|webhook[_-]?token|token)\b\s*[:=]\s*[\"']?)[^\s\"',;}]+"), r"\1***"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{10,}\b"), "sk-***"),
)


def redact_log_text(text: str) -> str:
    """Mask common API key or bearer token patterns before writing/exporting logs."""
    cleaned = text
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def rotate_log_file(path: Path, max_bytes: int = 5 * 1024 * 1024, backup_count: int = 3) -> None:
    """Rotate plain-text log file without keeping persistent OS file handles open."""
    try:
        if max_bytes <= 0 or not path.exists() or path.stat().st_size < max_bytes:
            return
        if backup_count <= 0:
            path.unlink()
            return
        for idx in range(backup_count, 0, -1):
            dst = path.with_name(f"{path.name}.{idx}")
            if idx == backup_count and dst.exists():
                dst.unlink()
            if idx > 1:
                prev = path.with_name(f"{path.name}.{idx - 1}")
                if prev.exists():
                    prev.replace(dst)
        if path.exists():
            path.replace(path.with_name(f"{path.name}.1"))
    except OSError:
        pass


class EventBus:
    """Thread-safe event hub that pushes real-time updates to WebSocket clients and logs/app.log."""

    def __init__(
        self,
        db: Database,
        max_memory_logs: int = 300,
        log_dir: Optional[Path] = None,
        max_file_bytes: int = 5 * 1024 * 1024,
        backup_count: int = 3,
    ) -> None:
        self.db = db
        self._clients: Set[WebSocket] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self.last_activity = monotonic()
        self._lock = threading.RLock()
        self._recent_logs: Deque[Dict[str, Any]] = deque(
            db.recent_logs(limit=max_memory_logs), maxlen=max_memory_logs
        )
        self._max_file_bytes = max_file_bytes
        self._backup_count = backup_count
        if log_dir is not None:
            self.log_dir = Path(log_dir)
        elif Path(db.db_path).resolve() == DB_PATH.resolve():
            self.log_dir = LOGS_DIR
        else:
            self.log_dir = Path(db.db_path).resolve().parent / "logs"
        self.app_log_path = self.log_dir / "app.log"

    def _append_file_log(self, entry: Dict[str, Any]) -> None:
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            rotate_log_file(
                self.app_log_path,
                max_bytes=self._max_file_bytes,
                backup_count=self._backup_count,
            )
            msg = redact_log_text(str(entry.get("message", ""))).replace("\r", " ").replace("\n", " | ")
            line = f"[{entry.get('ts', '')}] [{entry.get('level', 'INFO')}] [{entry.get('module', 'app')}] {msg}\n"
            with self.app_log_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def register(self, ws: WebSocket) -> None:
        await ws.accept()
        with self._lock:
            self._clients.add(ws)

    def unregister(self, ws: WebSocket) -> None:
        with self._lock:
            self._clients.discard(ws)

    def get_recent_logs(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._recent_logs)
        return items[-limit:]

    def log(self, level: str, module: str, message: str) -> Dict[str, Any]:
        safe_msg = redact_log_text(str(message))
        entry = self.db.append_log(level.upper(), module, safe_msg, ts=utc_now_str())
        self.last_activity = monotonic()
        with self._lock:
            self._recent_logs.append(entry)
            self._append_file_log(entry)
        self.broadcast({"type": "log", "data": entry})
        return entry

    def emit_status(self, snapshot: Dict[str, Any]) -> None:
        self.broadcast({"type": "status", "data": snapshot})

    def emit_human_required(self, reason: str, action_hint: str = "请在 Edge 窗口手动处理后点击「我已处理，继续」。") -> None:
        self.broadcast(
            {
                "type": "human_required",
                "data": {"reason": reason, "action_hint": action_hint},
            }
        )

    def broadcast(self, payload: Dict[str, Any]) -> None:
        loop = self._loop
        if not loop or loop.is_closed():
            return
        with self._lock:
            if not self._clients:
                return
        asyncio.run_coroutine_threadsafe(self._broadcast_async(payload), loop)

    async def _broadcast_async(self, payload: Dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._clients)
        dead: List[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        if dead:
            with self._lock:
                for ws in dead:
                    self._clients.discard(ws)
