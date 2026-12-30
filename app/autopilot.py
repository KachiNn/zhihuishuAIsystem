from __future__ import annotations

import threading
from time import monotonic, sleep
from typing import Any

from app.events import EventBus
from app.state import AppState

POLL_SEC = 4.0
STUCK_SEC = 240.0
MIN_GAP_SEC = 20.0
MAX_BACKOFF_SEC = 120.0


class AutoPilot:
    """空闲即自动开始批量练习；卡住自动重启；只有手动停止才真正停下。"""

    def __init__(self, state: AppState, bus: EventBus) -> None:
        self.state = state
        self.bus = bus
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._restarting = False
        self._failures = 0
        self._next_try = 0.0
        self._reopens = 0
        self._next_reopen = 0.0
        self._next_cookie = 0.0
        self._cookie_logged = False

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="auto-pilot", daemon=True)
        self._thread.start()
        self.bus.log("INFO", "autopilot",
                     "自动巡航待命中：不会自动开浏览器或开工，等你点过「开始刷课 / 批量练习」后才接管")

    def shutdown(self) -> None:
        self._stop.set()

    def _enabled(self) -> bool:
        try:
            cfg = self.state.config_mgr.get()
        except Exception:
            return True
        return bool(cfg.get("autopilot", {}).get("enabled", True))

    def _loop(self) -> None:
        while not self._stop.wait(POLL_SEC):
            if not self._enabled():
                self.state.update_autopilot({"state": "已关闭"})
                continue
            try:
                self._tick()
            except Exception as exc:  # 自动巡航自身不能因为异常退出
                self.bus.log("WARN", "autopilot", f"自动巡航异常：{exc}")

    def _tick(self) -> None:
        snap = self.state.snapshot()
        state_name = snap["engine_state"]
        if snap.get("manual_stop"):
            self.state.update_autopilot({"state": "已手动停止"})
            return
        # 程序启动后不自己动手：必须由用户点过「开始刷课 / 批量练习」才接管
        if not self.state.armed():
            self.state.update_autopilot({"state": "待命：点「开始」后自动接管"})
            return
        engine = self.state.mastery_engine
        if engine is not None and state_name in {"IDLE", "ERROR"}:
            try:
                alive = engine.is_active()
            except Exception:
                alive = False
            if alive:
                # 批量线程还在跑，状态被误改成了空闲：拉回运行态，避免重复启动
                self.state.set_engine_state("RUNNING_MASTERY")
                self.state.update_autopilot({"state": "批量练习进行中"})
                return
        if state_name in {"PAUSED", "WAITING_HUMAN", "STOPPING"}:
            self.state.update_autopilot(
                {"state": {"PAUSED": "已暂停", "WAITING_HUMAN": "等待人工处理"}.get(state_name, "正在停止")})
            return
        if state_name.startswith("RUNNING_"):
            self._watch_stuck(state_name)
            return
        if not snap["browser"]["open"]:
            self._reopen_browser()
            return
        self._reopens = 0
        self._keep_cookies()
        if not self._has_course(snap):
            self.state.update_autopilot({"state": "等待进入课程页"})
            return
        if monotonic() < self._next_try:
            return
        self._launch()

    COURSE_KINDS = {"course", "overview", "shared_course", "shared_overview",
                    "fusion_course", "fusion_overview"}

    def _keep_cookies(self) -> None:
        """每 60 秒把智慧树的会话 cookie 转成持久 cookie，重启后不用重新登录。"""
        if monotonic() < self._next_cookie:
            return
        self._next_cookie = monotonic() + 60
        browser = getattr(self.state, "browser_manager", None)
        if browser is None or not hasattr(browser, "persist_session_cookies"):
            return
        try:
            count = browser.persist_session_cookies()
        except Exception:
            return
        if count and not self._cookie_logged:
            self._cookie_logged = True
            self.bus.log("INFO", "autopilot", f"已把 {count} 条智慧树登录 Cookie 存成长期有效，下次启动不用重新登录")

    def _reopen_browser(self) -> None:
        """浏览器被关掉时一直自动重开（只有手动停止才不再重开），重试间隔逐步拉长。"""
        browser = getattr(self.state, "browser_manager", None)
        if browser is None:
            self.state.update_autopilot({"state": "等待浏览器打开"})
            return
        if monotonic() < self._next_reopen:
            self.state.update_autopilot({"state": "等待浏览器打开"})
            return
        self._reopens += 1
        delay = min(MAX_BACKOFF_SEC, 10.0 * self._reopens)
        self._next_reopen = monotonic() + delay
        self.state.update_autopilot({"state": f"浏览器未打开，正在自动重开（第 {self._reopens} 次）"})
        try:
            if self._reopens == 1 or self._reopens % 5 == 0:
                self.bus.log("WARN", "autopilot",
                             "浏览器不在了，自动重新打开并继续批量练习（不会停止任务）")
            res = browser.open(self.state.config_mgr.get())
            self.state.update_browser(res)
            if res.get("open"):
                self.bus.log("INFO", "autopilot", "浏览器已重新打开，继续批量练习")
        except Exception as exc:
            if self._reopens <= 2 or self._reopens % 10 == 0:
                self.bus.log("WARN", "autopilot",
                             f"自动重新打开浏览器失败（第 {self._reopens} 次，{int(delay)} 秒后重试）：{exc}")

    def _has_course(self, snap: dict) -> bool:
        """有课程/总览标签页，或记得上次的课程地址，都可以直接开工。"""
        if (snap.get("browser") or {}).get("page_kind") in self.COURSE_KINDS:
            return True
        engine = self.state.mastery_engine
        if engine is None:
            return False
        try:
            return bool(engine._saved_entry_url())
        except Exception:
            return False

    def _watch_stuck(self, state_name: str) -> None:
        if state_name != "RUNNING_MASTERY" or self._restarting:
            self.state.update_autopilot({"state": "批量练习进行中"})
            return
        idle_for = monotonic() - getattr(self.bus, "last_activity", monotonic())
        if idle_for < STUCK_SEC:
            self.state.update_autopilot({"state": "批量练习进行中"})
            return
        self._restarting = True
        try:
            self.bus.log("WARN", "autopilot", f"已 {int(idle_for)} 秒没有进展，自动重启批量练习")
            engine = self.state.mastery_engine
            if engine is not None:
                engine.stop()
            self.state.request_stop()
            deadline = monotonic() + 30
            while monotonic() < deadline and engine is not None and engine.is_active():
                sleep(0.5)
            self.state.reset_controls_for_start()
            self._next_try = monotonic() + MIN_GAP_SEC
        finally:
            self._restarting = False

    def _launch(self) -> None:
        engine = self.state.mastery_engine
        if engine is None or engine.is_active():
            return
        try:
            self.bus.log("INFO", "autopilot", "检测到空闲，自动开始批量练习（全自动巡航）")
            engine.start(self.state.config_mgr.get(), {})
        except Exception as exc:
            text = str(exc)
            login = "登录" in text
            self._failures += 1
            delay = 30.0 if login else min(MAX_BACKOFF_SEC, MIN_GAP_SEC * self._failures)
            self._next_try = monotonic() + delay
            self.state.update_autopilot(
                {"state": "等待登录智慧树" if login else "准备重试批量练习"})
            if login and self._failures % 5 != 1:
                return
            if self._failures <= 2 or self._failures % 10 == 0 or login:
                self.bus.log("WARN", "autopilot",
                             f"自动开始批量练习未成功（第 {self._failures} 次，{int(delay)} 秒后重试）：{text}")
        else:
            self._failures = 0
            self._next_try = monotonic() + MIN_GAP_SEC


def status_payload(state: AppState) -> dict[str, Any]:
    info = state.autopilot()
    try:
        enabled = bool(state.config_mgr.get().get("autopilot", {}).get("enabled", True))
    except Exception:
        enabled = True
    return {"enabled": enabled, **info}
