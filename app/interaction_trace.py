"""Opt-in, single-document, read-only timeline. Only allowlisted data leaves Edge."""
import asyncio
import json
from datetime import datetime

from app.browser import classify_url
from app.browser_security import SHARED_CHALLENGE
from app.embedded_quiz import OBSERVE_QUIZ, CHOICE_STATE
from app.page_diagnostics import trusted, route_of, sample
from app.ui_perception import UI_PERCEPTION


INSTALL = r"""() => {
    const observe = (__FLOW__), choice = (__CHOICE__), challenge = (__SECURITY__), ui = (__UI__)();
    const start = performance.now(), original = location.href;
    const elapsed = () => Math.round(performance.now() - start);
    const listeners = new AbortController();
    const buffer = [];
    let previous = '', timer, heartbeat, expiry, stopped = false, count = 0;
    const cardSelector = '.exam .answer-card .list > .item,.reviewTestOrExam .reviewS.stu-sheet span.custom-tree-answer-normal';
    const number = card => {
        const value = (card.querySelector('.font-sec-style-node') || card).textContent.trim();
        return /^\d{1,4}$/.test(value) ? Number(value) : 0;
    };
    function stop() {
        stopped = true;
        listeners.abort();
        observer.disconnect();
        clearTimeout(timer);
        clearInterval(heartbeat);
        clearTimeout(expiry);
    }
    function record(event, target, decision='none') {
        if (stopped) return;
        if (location.href !== original) return stop();
        const secure = !!challenge();
        const flow = secure ? {phase:'verification'} : observe();
        const panel = document.querySelector('.exam,.reviewTestOrExam');
        const video = document.querySelector('#vjs_container video,video');
        const media = !video ? 'absent' : video.ended ? 'ended' : video.paused ? 'paused' :
            video.readyState < 3 ? 'waiting' : 'playing';
        const cards = secure ? [] : [...document.querySelectorAll(cardSelector)].slice(0,500);
        const blank = cards.filter(card => card.matches('.custom-tree-answer-normal') ?
            card.classList.contains('no-answer') : !card.classList.contains('violet')).map(number).filter(Boolean);
        const scope = flow.bodies?.[0] || panel;
        const total = selector => secure || !scope ? 0 : [...scope.querySelectorAll(selector)].filter(ui.visible).length;
        const rows = secure || !scope ? [] : [...scope.querySelectorAll('.option')].filter(ui.visible);
        const selected = rows.length ? rows.filter(row => choice(row).on).length :
            total('input:checked,[aria-checked=true],.el-radio.is-checked,.el-checkbox.is-checked');
        const filled = secure || !scope ? 0 : [...scope.querySelectorAll('textarea,input[type=text],[contenteditable=true]')]
            .filter(node => ui.visible(node) && !!(node.value || node.textContent || '').trim()).length;
        const stage = flow.phase === 'none' && panel ? 'sheet' : flow.phase;
        const visibleRows = rows.length;
        const reachable = rows.filter(node => ui.hit(node)).length;
        const summary = {stage,media,cards:cards.length,blank,selected,filled,visibleRows,reachable,
            graded:total('.analyze,.correct-ops,.submit-footer .done') > 0};
        if (secure && event === 'click') return;
        const signature = JSON.stringify(summary);
        if (event === 'change' && previous === signature) return;
        previous = signature;
        let control = 'none', card = 0;
        if (!secure && target instanceof Element) {
            const item = target.closest(cardSelector);
            if (flow.control?.contains(target)) control = stage === 'review' ? 'return' : 'notice';
            else if (item) {control='card';card=number(item);}
            else if (target.closest('.class-question-select')) control='badge';
            else if (target.closest('.option,label,.el-radio,.el-checkbox,[role=radio],input[type=radio],input[type=checkbox]')) control='choice';
            else if (target.closest('.submit-btn,.submits,[class*=submit i]')) control='submit';
            else if (target.closest('[class*=close i],[aria-label="关闭"]')) control='close';
            else if (target.closest('.child-name,.chapter-item')) control='lesson';
            else if (target.closest('video,.vjs-control')) control='player';
            else if (target.closest('button,[role=button],.btn')) control='button';
            else control='other';
        }
        buffer.push({...summary,ms:elapsed(),event,control,card,decision,
            videoSecond:video && Number.isFinite(video.currentTime) ? Math.floor(video.currentTime) : 0});
        if (++count >= 5000) stop();
    }
    function schedule() {
        if (timer || stopped) return;
        timer = setTimeout(() => {timer = null;record('change');}, 100);
    }
    const observer = new MutationObserver(schedule);
    const options = {capture:true, passive:true, signal:listeners.signal};
    record('start');
    observer.observe(document.documentElement,{subtree:true,childList:true,attributes:true,
        attributeFilter:['class','hidden','disabled','aria-hidden','aria-checked','aria-selected','aria-disabled']});
    document.addEventListener('click', event => {
        if (event.isTrusted) record('click',event.target);
        schedule();
    }, options);
    for (const name of ['change','input','play','pause','ended','playing','waiting','transitionend'])
        document.addEventListener(name, schedule, options);
    window.addEventListener('pagehide',stop,options);
    heartbeat = setInterval(schedule, 1000);
    expiry = setTimeout(stop,3600000);
    return finish => {
        if (typeof finish === 'string') {
            if (!stopped) record('engine',null,finish);
            return;
        }
        if (finish && !stopped) {record('stop');stop();}
        return {events:buffer.splice(0),stopped,ms:elapsed()};
    };
}""".replace("__FLOW__", OBSERVE_QUIZ).replace("__CHOICE__", CHOICE_STATE).replace(
    "__SECURITY__", SHARED_CHALLENGE).replace("__UI__", UI_PERCEPTION)

ENUMS = {
    "stage": "none reminder question loading blocked ambiguous submitted review verification sheet".split(),
    "media": "absent ended paused waiting playing".split(),
    "event": "start change click stop engine".split(),
    "control": "none return notice card badge choice submit close lesson player button other".split(),
}


def sanitize(row):
    if not isinstance(row, dict) or any(row.get(key) not in values for key, values in ENUMS.items()):
        return None
    clean = {key: row[key] for key in ENUMS}
    if clean["event"] == "engine":
        if row.get("decision") not in ("observe","verification","read","review_only","manual","uncertain",
                "choice","submit","review","existing_review","return","notice","closed","play","lesson",
                "advancing","ended","stalled","pause","resume","stop"):
            return None
        clean["decision"] = row["decision"]
    for key in ("ms", "videoSecond", "card", "cards", "selected", "filled", "visibleRows", "reachable"):
        value = row.get(key)
        if type(value) is not int or not 0 <= value <= (4_000_000 if key == "ms" else 100_000):
            return None
        clean[key] = value
    blank = row.get("blank")
    clean["blank"] = [n for n in blank[:500] if type(n) is int and 0 < n < 10000] if isinstance(blank, list) else []
    clean["graded"] = row.get("graded") is True
    return clean


def install(context):
    candidates = []
    for page in context.pages if context else []:
        url = page.url
        if page.is_closed() or not trusted(url) or classify_url(url) == "login":
            continue
        if not page.evaluate("document.visibilityState === 'visible'"):
            continue
        if classify_url(url) in {"course","shared_course","fusion_course","quiz","shared_quiz","fusion_quiz"} or (
            route_of(url) == "study" or (sample(page) or {}).get("kind") in
            {"homework_detail_candidate","mastery_practice_candidate","mastery_overview_candidate","question_candidate"}
        ):
            if page.url == url:
                candidates.append(page)
    if len(candidates) != 1:
        raise ValueError("请在助手打开的 Edge 中仅保留一个前台课程或答题页，避免最小化窗口")
    return candidates[0].evaluate_handle(INSTALL)


class InteractionTrace:
    def __init__(self, state, folder):
        self.state = state
        self.folder = folder
        self.lock = asyncio.Lock()
        self.handle = self.task = self.path = None
        self.events = []
        self.elapsed = 0
        self.reason = "idle"
        self.mode = "manual"
        self.saved = False

    def status(self):
        return dict(active=self.handle is not None, mode=self.mode, count=len(self.events), ms=self.elapsed,
                    reason=self.reason, saved=self.saved, filename=self.path.name if self.path else "")

    def report(self):
        return dict(schema="zhs-interaction-1", mode=self.mode, duration_ms=self.elapsed, reason=self.reason,
                    events=self.events.copy())

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.report(), ensure_ascii=False), encoding="utf-8")
        temp.replace(self.path)

    def _begin(self, handle, mode):
        self.events = []
        self.elapsed = 0
        self.saved = False
        self.mode = mode
        self.path = self.folder / datetime.now().strftime("zhs_trace_%Y%m%d_%H%M%S_%f.json")
        self.reason = "recording"
        self.handle = handle

    def attach_course(self, page):
        def connect():
            if page is None or not trusted(page.url) or classify_url(page.url) == "login":
                raise ValueError("请先打开受信任的课程页面")
            return page.evaluate_handle(INSTALL)
        try:
            self._begin(self.state.browser_manager.run_in_thread(connect), "course")
        except Exception as exc:
            raise ValueError("无法启动旁路记录，请检查原课程页或取消勾选记录") from exc

    def signal(self, name):
        handle = self.handle
        if not handle or self.mode != "course":
            return
        def mark():
            if self.handle is handle:
                handle.evaluate("(read, name) => read(name)", name)
        try:
            self.state.browser_manager.run_in_thread(mark)
        except Exception:
            # A disappearing document must never interrupt the course worker.
            return

    def watch(self):
        self.task = asyncio.create_task(self._watch(self.handle))

    async def start(self):
        async with self.lock:
            if self.handle or self.state.snapshot()["engine_state"] not in {"IDLE", "ERROR"}:
                raise ValueError("请先停止自动任务或已有记录，再开始手动记录")
            manager = self.state.browser_manager
            if not manager:
                raise ValueError("请先打开 Edge")
            self._begin(await asyncio.to_thread(manager.run_in_thread, lambda: install(manager._context)), "manual")
            self.watch()
            return self.status()

    async def _watch(self, handle):
        while True:
            await asyncio.sleep(1)
            async with self.lock:
                if handle is not self.handle:
                    return
                finished = self.mode == "course" and self.state.snapshot()["engine_state"] in {"IDLE","ERROR"}
                await self._collect(finished)
                if not self.handle:
                    return

    async def _collect(self, finish):
        handle = self.handle
        def drain():
            batch = handle.evaluate("(read, finish) => read(finish)", finish)
            if batch["stopped"]:
                handle.dispose()
            return batch
        try:
            batch = await asyncio.to_thread(self.state.browser_manager.run_in_thread, drain)
            self.elapsed = min(4_000_000, max(0, int(batch["ms"])))
            rows = [item for row in batch["events"] if (item := sanitize(row))]
            self.events.extend(rows[:5000-len(self.events)])
            if batch["stopped"]:
                self.reason = "stopped" if finish else "ended"
                self.handle = None
            elif not rows:
                return
        except Exception:
            self.handle = None
            self.reason = "disconnected"
        if self.events:
            try:
                await asyncio.to_thread(self.save)
                self.saved = True
            except OSError:
                self.saved = False

    async def stop(self):
        async with self.lock:
            if self.handle:
                await self._collect(True)
            return self.status()
