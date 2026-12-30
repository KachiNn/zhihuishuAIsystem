"""Read-only component probes. Reports contain only finite vocabulary and booleans."""
from __future__ import annotations

import hashlib
import json
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error
from app.embedded_quiz import OBSERVE_QUIZ
from app.task_recognition import TASK_FIELDS, TASK_PROBE, task_kind
from app.perception import COMPONENT_PROBE, EXTRA_FIELDS, PageSnapshot

SHARED_HOST = "wisdom-mooc.zhihuishu.com"
STUDY_HOST = "studywisdomh5.zhihuishu.com"
LESSONS = (
    ".course-catalog .chapter-content > .chapter-item:not(:has(> .chapter-content-second)), "
    ".course-catalog .chapter-content > .chapter-item > .chapter-content-second, "
    ".wisdom-category-box .catalogue .item-main .child-info.hasvideo, "
    ":is([role=tree],nav[aria-label*=目录],[data-course-catalog]) "
    ":is([role=treeitem],li,[role=listitem]):is([data-type=video],[data-resource-type=video])"
)
LESSON_TARGET = r"""row => {
    if (row.closest('.item-test,[data-type=exam],[data-type=assignment]')) return null;
    if (row.matches('.child-info.hasvideo')) return row.querySelector('.child-name');
    if (row.matches('.chapter-item,.chapter-content-second')) return row.querySelector('.item-name');
    if (row.querySelector('[role=treeitem],li,[role=listitem]')) return null;
    const links = row.querySelectorAll('a,button,[role=button]');
    if (links.length !== 1 || links[0].matches(':disabled,[aria-disabled=true]')) return null;
    const href = links[0].getAttribute('href');
    if (href) {
        try {
            const target = new URL(href, location.href);
            if (target.origin !== location.origin || target.pathname !== location.pathname ||
                target.searchParams.get('recruitAndCourseId') !== new URL(location.href).searchParams.get('recruitAndCourseId'))
                return null;
        } catch { return null; }
    }
    return links[0];
}"""
REQUIRED = ("catalog", "lessons", "video", "player")
FIELDS = REQUIRED + ("category_tree", "chapter_test", "progress", "active", "homework", "homework_list", "questions",
                     "nav", "chapters", "exam", "next", "loaded", "visible", "embedded_quiz",
                     "quiz_reminder", "quiz_review", "quiz_loading", "quiz_ambiguous", "quiz_blocked") + TASK_FIELDS + EXTRA_FIELDS
PROBE = r"""() => {
 const flow = (__EMBEDDED__)();
 const embedded = flow.bodies.length > 0;
 const tasks = (__TASKS__)();
 const has = s => !!document.querySelector(s);
 const lessons = document.querySelectorAll('__ROWS__');
 const controls = Array.from(document.querySelectorAll(
   'nav a, a, button, [role=tab], [role=menuitem], [role=button], li, .el-tabs__item, [class*=menu]'))
   .slice(0,500).map(n => (n.textContent||'').replace(/\s+/g,'')).filter(t => t.length <= 24);
 const matches = r => controls.some(t=>r.test(t));
 return {
   catalog: has('.course-catalog, .wisdom-category-box .catalogue') || lessons.length > 0,
   category_tree: has('.wisdom-category-box .catalogue .item-main'),
   chapter_test: has('.catalogue .item-test'),
   lessons: Array.from(lessons).some(r=>(__TARGET__)(r)?.textContent.trim()),
   video: has('video'), player: has('#vjs_container video'),
   active: Array.from(lessons).some(r=>r.matches('.current,[aria-current=true],[aria-current=step],[aria-selected=true]')),
   progress: has('.finish-icon, progress, [role=progressbar], [class*=progress]'),
   chapters: has('[class*=chapter], [class*=catalog], [class*=lesson]') || matches(/章节|目录|课时/),
   nav: has('nav,[role=navigation],[role=menu],.el-tabs__nav'),
   ...tasks,
   ...(__COMPONENTS__)(),
   embedded_quiz: embedded,
   quiz_reminder: flow.phase==='reminder', quiz_review: ['review','submitted'].includes(flow.phase),
   quiz_loading: flow.phase==='loading', quiz_ambiguous: flow.phase==='ambiguous', quiz_blocked: flow.phase==='blocked',
   questions: embedded || tasks.questions,
   exam: matches(/考试|测验|测试/), next: matches(/下一节|下一课时|下一讲/),
   loaded: document.readyState !== 'loading', visible: document.visibilityState === 'visible'
 };
}""".replace("__ROWS__", LESSONS).replace("__TARGET__", LESSON_TARGET).replace("__EMBEDDED__", OBSERVE_QUIZ).replace(
    "__TASKS__", TASK_PROBE).replace("__COMPONENTS__", COMPONENT_PROBE)


def trusted(url):
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and p.port in (None, 443) and p.username is None
                and (p.hostname == "zhihuishu.com" or (p.hostname or "").endswith(".zhihuishu.com")))
    except ValueError:
        return False


def route_of(url):
    p = urlsplit(url)
    path = p.path.rstrip("/")
    if path == "/study/index":
        ids = parse_qs(p.query, keep_blank_values=True).get("recruitAndCourseId", [])
        return "study" if len(ids) == 1 and ids[0].strip() else "study_missing_id"
    if p.hostname == SHARED_HOST:
        if path == "/examAnalysis":
            return "shared_review"
        if path.startswith("/pointOfMastery/"):
            return "shared_result"
    if path.startswith("/course/courseVideo/"):
        return "video_detail"
    if path == "/stuStudy/aiStudy":
        return "fusion"
    if "/learnPage/" in path:
        return "learn"
    return "other"


def classify_features(route, raw):
    snapshot = PageSnapshot.from_probe(route, raw, FIELDS)
    f = {k: k in snapshot.signals for k in FIELDS}
    components = snapshot.components()
    candidates = {item["name"] for item in components if item["score"] >= item["threshold"]}
    missing = [k for k in REQUIRED if not f[k]]
    if route == "study_missing_id":
        missing.append("course_id")
    task = None if f["embedded_quiz"] else task_kind(f)
    if route in ("shared_review", "shared_result"):
        kind = route
    elif route == "video_detail":
        kind = "video_detail"
    elif route == "study" and not missing:
        kind = "shared_candidate"
    elif task:
        kind = task
    elif (f["video"] and (f["catalog"] or f["chapters"] or "catalog" in candidates)) or route in ("study", "study_missing_id", "fusion", "learn"):
        kind = "learning_candidate"
    elif f["video"]:
        kind = "video_candidate"
    elif f["nav"] and (f["homework"] or f["mastery"] or f["exam"]):
        kind = "home_candidate"
    else:
        kind = "unknown"
    layout = [k for k in FIELDS if f[k] and k not in ("loaded", "visible", "progress", "active")]
    stable = [k for k in layout if not k.startswith(("quiz_", "overlay_")) and k != "lesson_focus"
              and not (f["embedded_quiz"] and k in ("embedded_quiz", "questions"))]
    fingerprint = hashlib.sha256("|".join(stable).encode()).hexdigest()[:16]
    course = kind in ("shared_candidate", "learning_candidate")
    return dict(route=route, kind=kind, features=f, fingerprint=fingerprint,
                catalog_layout="category_tree" if f["category_tree"] else ("chapter" if f["catalog"] else None),
                template="shared" if course and (route.startswith("study") or f["catalog"]) else None,
                missing=missing if course and (route.startswith("study") or f["catalog"]) else [],
                components=components, matched=layout, frames=[])


def analyze(url, features):
    if not trusted(url):
        return None
    result = classify_features(route_of(url), features)
    host = urlsplit(url).hostname
    result["site"] = host if host in {SHARED_HOST, STUDY_HOST, "wisdomvid.zhihuishu.com",
        "fusioncourseh5.zhihuishu.com", "onlineweb.zhihuishu.com", "www.zhihuishu.com"} else "other_zhihuishu"
    return result


def sample(target):
    url = target.url
    if not trusted(url):
        return None
    data = target.evaluate(PROBE)
    if target.url != url:
        return None
    return analyze(url, data)


def collect(context):
    if context is None:
        raise RuntimeError("请先打开助手的 Edge")
    pages, skipped, failures = [], 0, 0
    for page in list(context.pages):
        try:
            main = sample(page)
            if main is None:
                skipped += 1
                continue
            frames = [f for f in page.frames if f != page.main_frame]
            main["frame_count"] = len(frames)
            for frame in frames[:12]:
                try:
                    sub = sample(frame)
                    if sub:
                        main["frames"].append(sub)
                except Error:
                    failures += 1
            pages.append(main)
        except Error:
            failures += 1
    layouts = {}
    for page in pages:
        for part in (page, *page["frames"]):
            key = part["fingerprint"]
            layouts[key] = layouts.get(key, 0) + 1
    return dict(schema=1, pages=pages, skipped=skipped, failures=failures, layouts=layouts)


def replay(report):
    if report.get("schema") != 1:
        raise ValueError("Unsupported diagnostic schema")
    def read(item):
        route = item["route"]
        if route not in ("study", "study_missing_id", "video_detail", "fusion", "learn", "other", "shared_result", "shared_review"):
            raise ValueError("Unknown route")
        return classify_features(route, item["features"])
    return [{**read(p), "frames": [read(f) for f in p.get("frames", [])]} for p in report["pages"]]


if __name__ == "__main__":
    import sys
    with open(sys.argv[1], encoding="utf-8-sig") as src:
        for page in replay(json.load(src)):
            print(page["route"], page["kind"], page["fingerprint"], page["missing"])

