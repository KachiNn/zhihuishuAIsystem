from __future__ import annotations

import json
import os
import time

from concurrent.futures import Future
from queue import Empty, Queue
from threading import Lock, Thread, current_thread
from urllib.parse import parse_qs, unquote, urlsplit

from playwright.sync_api import Error, Page, TimeoutError, sync_playwright

from app.config import DATA_DIR, ConfigManager, build_direct_env, ensure_writable_temp_env
from app.direct_proxy import DirectForwardProxy, is_fake_ip_dns_active
from app.events import EventBus
from app.page_diagnostics import SHARED_HOST, STUDY_HOST, route_of, trusted, sample
from app.state import AppState


def build_launch_args(browser_cfg: dict, direct_proxy_url: str | None = None) -> list[str]:
    args = ["--disable-features=CalculateNativeWinOcclusion"]
    if direct_proxy_url:
        args.extend([f"--proxy-server={direct_proxy_url}", "--proxy-bypass-list=<-loopback>"])
        return args
    if browser_cfg.get("direct_no_proxy", True):
        args.append("--no-proxy-server")
    if browser_cfg.get("doh_enabled", False):
        template = browser_cfg.get("doh_template") or "https://doh.pub/dns-query"
        args.extend(["--enable-features=DnsOverHttps", f"--dns-over-https-templates={template}"])
    return args


FUSION_HOST = "fusioncourseh5.zhihuishu.com"


def shared_course_id(url: str) -> str:
    parts = urlsplit(url)
    if parts.hostname != SHARED_HOST and not (trusted(url) and route_of(url) == "study"):
        return ""
    return parse_qs(parts.query).get("recruitAndCourseId", [""])[0]


def classify_url(url: str) -> str:
    if not url:
        return "none"
    parts = urlsplit(url)
    if parts.hostname == STUDY_HOST:
        return "shared_course" if trusted(url) and route_of(url) == "study" else "other"
    if parts.hostname == SHARED_HOST:
        path = parts.path.rstrip("/")
        if path.startswith("/pointOfMastery/"):
            return "shared_result"
        return {
            "/study/index": "shared_course",
            "/study/analysis": "shared_overview",
            "/exam": "shared_quiz",
            "/examAnalysis": "shared_review",
        }.get(path, "other")
    if parts.hostname == FUSION_HOST:
        path = parts.path.rstrip("/")
        if path == "/stuStudy/aiStudy":
            return "fusion_course"
        if path == "/mastery/index":
            return "fusion_overview"
        for prefix, kind in (
            ("/exam/", "fusion_quiz"),
            ("/point/", "fusion_result"),
            ("/examPreview/", "fusion_review"),
        ):
            if path.startswith(prefix) and any(unquote(seg).strip() for seg in path[len(prefix):].split("/")):
                return kind
        return "other"
    for fragment, kind in (
        ("login.zhihuishu", "login"),
        ("/learnPage/", "course"),
        ("/singleCourse/knowledgeStudy/", "overview"),
        ("studentReviewTestOrExam", "quiz"),
    ):
        if fragment in url:
            return kind
    if "zhihuishu" in url and any(route in url for route in ("/point/", "/examPreview/", "/masteryHistory/")):
        return "review"
    return "other"


def is_page_closed_error(exc: Exception) -> bool:
    return isinstance(exc, Error) and (
        type(exc).__name__ == "TargetClosedError"
        or "target page, context or browser has been closed" in str(exc).lower()
    )


def _is_blank(url: str) -> bool:
    return not url or url in {"about:blank", "edge://newtab/", "chrome://newtab/"}


def _page_priority(url: str) -> int:
    if _is_blank(url):
        return 0
    return {
        "course": 6, "overview": 5, "shared_overview": 5, "fusion_overview": 5,
        "shared_course": 4, "fusion_course": 4,
        "quiz": 4, "shared_quiz": 4, "fusion_quiz": 4,
        "review": 3, "shared_result": 3, "shared_review": 3, "fusion_result": 3, "fusion_review": 3,
        "login": 2, "other": 1,
    }[classify_url(url)]


class BrowserManager:
    def __init__(self, config_mgr: ConfigManager, bus: EventBus, state: AppState) -> None:
        self.config_mgr = config_mgr
        self.bus = bus
        self.state = state
        self._status = state.snapshot()["browser"]
        self._queue = Queue()
        self._thread_lock = Lock()
        self._thread = None
        self._playwright = None
        self._context = None
        self._active_page = None
        self._entry_page = None
        self._saved_at = 0.0
        self._discard_state = False
        self._pages_check_at = 0.0
        self._direct_proxy: DirectForwardProxy | None = None

    def run_in_thread(self, fn, *args, **kwargs):
        if current_thread() is self._thread:
            return fn(*args, **kwargs)
        with self._thread_lock:
            if self._thread is None:
                self._thread = Thread(target=self._serve, name="playwright-edge", daemon=True)
                self._thread.start()
        result = Future()
        self._queue.put((result, fn, args, kwargs))
        return result.result()

    def _serve(self) -> None:
        while True:
            try:
                result, fn, args, kwargs = self._queue.get(
                    timeout=0.5 if self._context is not None else None
                )
            except Empty:
                # Let Playwright receive browser close events while the engine waits.
                if self._pages_check_at and time.monotonic() >= self._pages_check_at:
                    self._confirm_pages_closed()
                page = self._active_page
                if page is None and self._context is not None and self._context.pages:
                    page = self._context.pages[0]
                if page is not None:
                    try:
                        page.wait_for_timeout(0)
                    except Error:
                        self._detect_active_page()
                continue
            try:
                result.set_result(fn(*args, **kwargs))
            except BaseException as exc:
                result.set_exception(exc)

    def get_status(self) -> dict:
        return self._status.copy()

    def _publish(self, **patch) -> dict:
        updated = {**self._status, **patch}
        if updated != self._status:
            self._status = updated
            self.state.update_browser(updated.copy())
        return updated.copy()

    def _mark_closed(self) -> dict:
        was_open = self._status["open"]
        self._active_page = None
        self._entry_page = None
        status = self._publish(open=False, active_url="", page_kind="none", page_title="")
        if was_open:
            self.bus.log("WARN", "browser", "Edge 窗口已关闭（标签页全部关闭或浏览器退出），批量任务随之停下")
            self.state.request_stop()
        return status

    def _context_closed(self, context) -> None:
        if self._context is context:
            self._context = None
            self._mark_closed()

    def _page_closed(self, context) -> None:
        if self._context is not context:
            return
        # 平台切题、跳转新窗口时常会短暂关掉旧标签页，先给 3 秒缓冲再判定窗口关闭，
        # 避免把这种瞬间当成"Edge 被关掉"而打断整批任务。
        self._pages_check_at = time.monotonic() + 3.0

    def _confirm_pages_closed(self) -> None:
        self._pages_check_at = 0.0
        context = self._context
        if context is None:
            return
        try:
            alive = any(not page.is_closed() for page in context.pages)
        except Error:
            alive = False
        if not alive:
            self._mark_closed()

    def build_clean_env(self) -> dict[str, str]:
        return ensure_writable_temp_env(build_direct_env())

    def open(self, cfg: dict) -> dict:
        return self.run_in_thread(self._open, cfg)

    COOKIE_KEEP_DAYS = 30

    def persist_session_cookies(self, domains: tuple[str, ...] = ("zhihuishu.com",), days: int | None = None) -> int:
        """把智慧树域下的会话级 cookie 转成持久 cookie，重启后不用重新登录。"""
        keep_days = self.COOKIE_KEEP_DAYS if days is None else days

        def run():
            context = self._context
            if context is None:
                return 0
            try:
                cookies = context.cookies()
            except Error as exc:
                if is_page_closed_error(exc):
                    return 0
                raise
            expires = int(time.time()) + int(keep_days) * 86400
            patched = []
            for cookie in cookies:
                domain = str(cookie.get("domain") or "").lstrip(".")
                if not any(domain == item or domain.endswith("." + item) for item in domains):
                    continue
                try:
                    current = float(cookie.get("expires", -1) or -1)
                except (TypeError, ValueError):
                    current = -1
                if current > time.time() + 3600:
                    continue
                item = {key: cookie[key] for key in
                        ("name", "value", "domain", "path", "secure", "httpOnly", "sameSite")
                        if key in cookie}
                item["expires"] = expires
                patched.append(item)
            if not patched:
                return 0
            try:
                context.add_cookies(patched)
            except Error:
                return 0
            return len(patched)

        return self.run_in_thread(run)

    def _open(self, cfg: dict) -> dict:
        if self._context is not None:
            status = self._detect_active_page()
            if status["open"]:
                try:
                    self._active_page.bring_to_front()
                except Error as exc:
                    if not is_page_closed_error(exc):
                        raise
                status = self._detect_active_page()
                if status["open"]:
                    return status
            if self._context is not None:
                self._context.new_page()
                return self._navigate_to_start(cfg.get("browser", {}))

        browser_cfg = cfg.get("browser", {})
        profile_dir = str(self.config_mgr.resolve_profile_dir(cfg))
        direct = bool(browser_cfg.get("direct_no_proxy", True))
        doh = bool(browser_cfg.get("doh_enabled", False))
        direct_proxy_url = None
        if direct and (doh or is_fake_ip_dns_active()):
            if self._direct_proxy is None:
                self._direct_proxy = DirectForwardProxy(force_doh=True)
            direct_proxy_url = self._direct_proxy.start()
            self.bus.log(
                "INFO",
                "browser",
                f"已启用内置国内纯 IP DoH 直连转发器（223.5.5.5 / {direct_proxy_url}），绕过 VPN TUN Fake-IP 劫持",
            )
        self._publish(
            profile_dir=profile_dir,
            direct_no_proxy=direct,
            doh_enabled=doh or bool(direct_proxy_url),
        )
        try:
            if self._playwright is None:
                self._playwright = sync_playwright().start()
            context = self._playwright.chromium.launch_persistent_context(
                user_data_dir=profile_dir,
                channel=browser_cfg.get("edge_channel", "msedge"),
                headless=False,
                no_viewport=True,
                args=build_launch_args(browser_cfg, direct_proxy_url=direct_proxy_url),
                env=self.build_clean_env() if direct else ensure_writable_temp_env(dict(os.environ)),
            )
        except Error as exc:
            message = str(exc).lower()
            lock_indicators = (
                "processsingleton", "singletonlock", "profile in use", "profile is in use",
                "already in use", "existing browser session", "exitcode=0",
                "gracefully close", "process did exit: status=0",
            )
            if any(marker in message for marker in lock_indicators):
                raise RuntimeError(
                    "Edge 用户数据目录已被占用。请关闭占用该目录的 Edge，"
                    "或在设置中切换为「本项目独立目录」。"
                ) from exc
            raise RuntimeError(f"无法启动 Edge：{exc}") from exc

        self._context = context
        context.on("close", lambda _: self._context_closed(context))
        self._restore_state()

        def watch_page(page):
            page.on("close", lambda _: self._page_closed(context))

        context.on("page", watch_page)
        for page in context.pages:
            watch_page(page)
        return self._navigate_to_start(browser_cfg)

    def _navigate_to_start(self, browser_cfg: dict) -> dict:
        status = self._detect_active_page()
        start_url = browser_cfg.get("start_url", "https://www.zhihuishu.com/")
        if status["open"] and start_url and _is_blank(status["active_url"]):
            try:
                self._active_page.goto(start_url, wait_until="domcontentloaded", timeout=15000)
            except TimeoutError:
                self.bus.log("WARN", "browser", f"打开起始页超时：{start_url}")
            except Error as exc:
                if not is_page_closed_error(exc):
                    self.bus.log("WARN", "browser", f"无法打开起始页：{exc}")
            status = self._detect_active_page()
        return status

    def _state_path(self):
        return DATA_DIR / "browser_state.json"

    def _restore_state(self) -> None:
        """把上次保存的登录 Cookie 和 localStorage 灌回去，避免每次重启都要重新登录。"""
        try:
            data = json.loads(self._state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        cookies = data.get("cookies") or []
        now = time.time()
        keep = []
        for cookie in cookies:
            expires = cookie.get("expires")
            if isinstance(expires, (int, float)) and expires > 0 and expires < now:
                continue
            keep.append(cookie)
        restored = 0
        if keep:
            try:
                self._context.add_cookies(keep)
                restored = len(keep)
            except Error as exc:
                self.bus.log("WARN", "browser", f"恢复登录 Cookie 失败：{exc}")
        origins = data.get("origins") or []
        store = {}
        for origin in origins:
            host = str(origin.get("origin") or "")
            items = origin.get("localStorage") or []
            pairs = {str(item.get("name")): str(item.get("value")) for item in items
                     if item.get("name") is not None}
            if host and pairs:
                store[host] = pairs
        if store:
            payload = (
                "(() => { const store = " + json.dumps(store, ensure_ascii=False) + ";"
                " const items = store[location.origin]; if (!items) return;"
                " try { for (const k in items) { if (!localStorage.getItem(k))"
                " localStorage.setItem(k, items[k]); } } catch (e) {}"
                " })()"
            )
            try:
                self._context.add_init_script(payload)
            except Error:
                pass
        if restored:
            self.bus.log("INFO", "browser", f"已恢复上次的登录状态（{restored} 条 Cookie）")

    def _save_state(self, force: bool = False) -> None:
        context = self._context
        if context is None:
            return
        now = time.monotonic()
        if not force and now - self._saved_at < 15:
            return
        self._saved_at = now
        try:
            state = context.storage_state()
        except Error:
            return
        cookies = state.get("cookies") or []
        if not cookies:
            return
        expires = int(time.time()) + 30 * 86400
        for cookie in cookies:
            try:
                current = float(cookie.get("expires", -1) or -1)
            except (TypeError, ValueError):
                current = -1
            if current <= 0:  # 会话 cookie 存成持久，换进程也能恢复
                cookie["expires"] = expires
        origins = [item for item in (state.get("origins") or [])
                   if "zhihuishu.com" in str(item.get("origin") or "")
                   and item.get("localStorage")]
        try:
            path = self._state_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"cookies": cookies, "origins": origins,
                                       "saved_at": time.strftime("%Y-%m-%d %H:%M:%S")},
                                      ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            self.bus.log("WARN", "browser", f"保存登录状态失败：{exc}")

    def close(self) -> dict:
        return self.run_in_thread(self._release)

    def discard_and_close(self) -> dict:
        """关闭浏览器且不把当前 Cookie/localStorage 回写到 browser_state.json。"""
        self._discard_state = True
        try:
            return self.run_in_thread(self._release)
        finally:
            self._discard_state = False

    def clear_site_storage(self) -> int:
        """在关闭前尽力清空智慧树页面的 localStorage/sessionStorage。"""
        return self.run_in_thread(self._clear_site_storage)

    def _clear_site_storage(self) -> int:
        context = self._context
        if context is None:
            return 0
        cleared = 0
        for page in context.pages:
            try:
                if page.is_closed() or "zhihuishu.com" not in page.url:
                    continue
                page.evaluate(
                    "() => { try { localStorage.clear(); sessionStorage.clear(); } catch (e) {} }"
                )
                cleared += 1
            except Exception:
                continue
        return cleared

    def _release(self) -> dict:
        discard = self._discard_state
        context, self._context = self._context, None
        playwright, self._playwright = self._playwright, None
        direct_proxy, self._direct_proxy = self._direct_proxy, None
        try:
            if context is not None:
                self._context = context
                if discard:
                    try:
                        context.clear_cookies()
                    except Error:
                        pass
                else:
                    self._save_state(force=True)
                self._context = None
                context.close()
        except Error as exc:
            if not is_page_closed_error(exc):
                self.bus.log("WARN", "browser", f"关闭 Edge 时出现错误：{exc}")
        finally:
            try:
                if playwright is not None:
                    playwright.stop()
            finally:
                if direct_proxy is not None:
                    direct_proxy.stop()
                status = self._mark_closed()
        return status

    def detect_active_page(self) -> dict:
        return self.run_in_thread(self._detect_active_page)

    def _detect_active_page(self) -> dict:
        context = self._context
        if context is None:
            return self._mark_closed()
        pages = [page for page in context.pages if not page.is_closed()]
        ranked = []
        for page in pages:
            url = page.url
            kind = classify_url(url)
            priority = _page_priority(url)
            focused = False
            if trusted(url) and route_of(url) == "study" and urlsplit(url).hostname != SHARED_HOST:
                try:
                    report = sample(page)
                except Error:
                    continue
                if not report:
                    continue
                focused = report["features"]["visible"]
                if report["kind"] == "shared_candidate":
                    kind, priority = "shared_course", 4
                else:
                    kind, priority = "learning_candidate", 1.5
            elif kind == "other" and trusted(url) and route_of(url) == "video_detail":
                kind, priority = "video_detail", 1.25
            ranked.append((priority, focused, page, kind, url))
        for _, _, page, kind, url in sorted(ranked, key=lambda item: item[:2], reverse=True):
            try:
                title = page.title()
            except Error as exc:
                if is_page_closed_error(exc):
                    continue
                title = ""
            if not page.is_closed() and page.url == url:
                self._active_page = page
                self._save_state()  # 定时落盘登录状态，浏览器被强关也不会丢
                return self._publish(
                    open=True, active_url=page.url, page_kind=kind, page_title=title,
                )
        return self._mark_closed()

    def get_active_page(self) -> Page | None:
        """Return the locked page for use on the Playwright thread."""
        return self._active_page

    def open_page(self, url: str, wait_until: str = "domcontentloaded", timeout: int = 20000) -> Page:
        """Reuse an idle tab when possible, otherwise open a new one, then navigate to url."""
        def run():
            context = self._context
            if context is None:
                raise RuntimeError("Edge 尚未启动，请先点击「打开浏览器」")
            page = self._entry_page
            if page is None or page.is_closed():
                page = None
                for tab in context.pages:
                    if tab.is_closed():
                        continue
                    if tab.url in {"about:blank", "about:newtab", "edge://newtab/"}:
                        page = tab
                        break
                if page is None:
                    for tab in context.pages:
                        if not tab.is_closed() and classify_url(tab.url) in {"login", "other"}:
                            page = tab
                            break
            if page is None:
                page = context.new_page()
            self._entry_page = page
            page.goto(url, wait_until=wait_until, timeout=timeout)
            self._active_page = page
            self._detect_active_page()
            return page
        return self.run_in_thread(run)
